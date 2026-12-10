"""Paired diagnostic for the PPO delay/conflict trade-off.

This is an analysis tool, not part of the serving path. It drives the paired
evaluation trajectory with a driver policy (the baseline by default) and, at
every recorded decision state, compares what the candidate policy would choose
with what the driver chooses. It reports the measured score, priority-weighted
delay, unweighted total delay and residual-conflict counts behind each choice,
so a delay regression can be attributed rather than guessed at.

Usage::

    PYTHONPATH=backend .venv/bin/python backend/ml/diagnose_ppo_tradeoff.py \
        --candidate-artifact backend/ml/artifacts/v2_candidate_feedfix

The baseline checkpoint is only read. Nothing is written unless ``--output`` is
given.
"""
from __future__ import annotations

import argparse
import json
import statistics
from collections import Counter
from pathlib import Path

import torch

from app.config import settings
from app.domain.ppo import PPOAgent, build_features
from app.domain.state import advance, apply_action, initialise_state
from ml import train_ppo as T


def _record(item: dict) -> dict:
    outcome = item["expected_outcome"]
    residual = outcome.get("residual_conflicts") or []
    severity = {name: 0 for name in ("CRITICAL", "HIGH", "MEDIUM", "LOW")}
    types: dict[str, int] = {}
    for conflict in residual:
        severity[conflict["severity"]] = severity.get(conflict["severity"], 0) + 1
        types[conflict["type"]] = types.get(conflict["type"], 0) + 1
    action = item["action"]
    return {
        "candidate_id": item["candidate_id"],
        "action_type": action.get("type"),
        "source": item.get("source"),
        "hold_min": int(action.get("hold_min", 0) or 0),
        "target_train": action.get("train_id"),
        "score": float(item["score"]),
        "weighted_delay": outcome.get("weighted_delay"),
        "total_delay_min": outcome.get("total_delay_min"),
        "residual_conflicts": len(residual),
        "residual_severity": severity,
        "residual_types": types,
    }


def _mean(values) -> float | None:
    values = [value for value in values if value is not None]
    return round(statistics.fmean(values), 3) if values else None


def _summary(rows: list[dict], policy: str) -> dict:
    return {
        "mean_score": _mean(row[policy]["score"] for row in rows),
        "mean_weighted_delay": _mean(
            row[policy]["weighted_delay"] for row in rows
        ),
        "mean_total_delay_min": _mean(row[policy]["total_delay_min"] for row in rows),
        "mean_residual_conflicts": _mean(
            row[policy]["residual_conflicts"] for row in rows
        ),
        "action_type_counts": dict(
            Counter(row[policy]["action_type"] for row in rows).most_common()
        ),
    }


def collect(
    *,
    driver: PPOAgent,
    candidate: PPOAgent,
    seeds: list[int],
    scenarios: list[str],
) -> list[dict]:
    """Record the driver trajectory and both policies' choices on it."""
    assert driver.available, driver.reason
    assert candidate.available, candidate.reason
    driver.model.eval()
    candidate.model.eval()
    rows: list[dict] = []
    skipped = 0
    with torch.no_grad():
        for scenario in scenarios:
            for seed in seeds:
                state = initialise_state(scenario, seed_override=seed)
                advance(state, 5 + (seed % 10))
                for step in range(T.STEPS_PER_EPISODE):
                    if state["status"] != "RUNNING":
                        break
                    prepared = T._eligible_payload(state)
                    if prepared is None:
                        skipped += 1
                        advance(state, T.STEP_MINUTES)
                        continue
                    eligible = prepared["eligible"]
                    payload = prepared["payload"]
                    candidates = T._candidate_dicts(eligible)
                    global_vector, candidate_matrix = build_features(
                        state, payload["conflicts"], candidates
                    )
                    g_t = torch.from_numpy(global_vector)
                    c_t = torch.from_numpy(candidate_matrix)
                    driver_logits, _ = driver.model(g_t, c_t)
                    candidate_logits, _ = candidate.model(g_t, c_t)
                    driver_choice = eligible[int(torch.argmax(driver_logits).item())]
                    candidate_choice = eligible[
                        int(torch.argmax(candidate_logits).item())
                    ]
                    best = min(eligible, key=lambda item: item["score"])
                    do_nothing = next(
                        (
                            item
                            for item in eligible
                            if item["action"].get("type") == "DO_NOTHING"
                        ),
                        None,
                    )
                    rows.append(
                        {
                            "scenario": scenario,
                            "seed": seed,
                            "step": step,
                            "eligible_count": len(eligible),
                            "baseline": _record(driver_choice),
                            "candidate": _record(candidate_choice),
                            "best": _record(best),
                            "do_nothing": _record(do_nothing) if do_nothing else None,
                            "all": [_record(item) for item in eligible],
                        }
                    )
                    try:
                        apply_action(state, driver_choice["action"])
                    except Exception:  # noqa: BLE001 - diagnostic must not crash
                        pass
                    advance(state, T.STEP_MINUTES)
    if rows:
        rows[0]["_skipped"] = skipped
    return rows


def report(rows: list[dict]) -> dict:
    if not rows:
        return {"decisions": 0, "note": "No evaluable decisions were produced."}

    differing = [
        row
        for row in rows
        if row["baseline"]["candidate_id"] != row["candidate"]["candidate_id"]
    ]
    score_deltas = [row["candidate"]["score"] - row["baseline"]["score"] for row in rows]
    total_deltas = [
        row["candidate"]["total_delay_min"] - row["baseline"]["total_delay_min"]
        for row in differing
        if row["candidate"]["total_delay_min"] is not None
        and row["baseline"]["total_delay_min"] is not None
    ]
    ordered = sorted(score_deltas)
    total_gain = sum(delta for delta in ordered if delta < 0)

    cpsat = {
        "states_with_cpsat": 0,
        "states_where_cpsat_best": 0,
        "candidate_picked_cpsat": 0,
        "correct_cpsat_picks": 0,
        "false_cpsat_picks": 0,
        "regret_false_cpsat_picks": 0.0,
    }
    for row in rows:
        if any(item["source"] == "CP_SAT" for item in row["all"]):
            cpsat["states_with_cpsat"] += 1
        best_is_cpsat = row["best"]["source"] == "CP_SAT"
        picked_is_cpsat = row["candidate"]["source"] == "CP_SAT"
        if best_is_cpsat:
            cpsat["states_where_cpsat_best"] += 1
        if picked_is_cpsat:
            cpsat["candidate_picked_cpsat"] += 1
            if best_is_cpsat:
                cpsat["correct_cpsat_picks"] += 1
            else:
                cpsat["false_cpsat_picks"] += 1
                cpsat["regret_false_cpsat_picks"] += (
                    row["candidate"]["score"] - row["best"]["score"]
                )

    def top1(policy: str) -> dict:
        strict = sum(
            1
            for row in rows
            if row[policy]["candidate_id"] == row["best"]["candidate_id"]
        )
        tied = sum(
            1
            for row in rows
            if abs(row[policy]["score"] - row["best"]["score"]) <= 1e-9
        )
        return {
            "strict_pct": round(100 * strict / len(rows), 2),
            "score_tied_pct": round(100 * tied / len(rows), 2),
        }

    multiple_best_ties = sum(
        1
        for row in rows
        if sum(
            1
            for item in row["all"]
            if abs(item["score"] - row["best"]["score"]) <= 1e-9
        )
        > 1
    )

    by_scenario = {}
    for scenario in sorted({row["scenario"] for row in rows}):
        subset = [row for row in rows if row["scenario"] == scenario]
        deltas = [
            row["candidate"]["score"] - row["baseline"]["score"] for row in subset
        ]
        by_scenario[scenario] = {
            "decisions": len(subset),
            "mean_score_delta": round(statistics.fmean(deltas), 3),
            "candidate_better": sum(1 for delta in deltas if delta < -0.01),
            "candidate_worse": sum(1 for delta in deltas if delta > 0.01),
        }

    return {
        "decisions": len(rows),
        "skipped": rows[0].get("_skipped", 0),
        "baseline": _summary(rows, "baseline"),
        "candidate": _summary(rows, "candidate"),
        "best": _summary(rows, "best"),
        "score_delta": {
            "mean": round(statistics.fmean(score_deltas), 3),
            "median": round(statistics.median(score_deltas), 3),
            "candidate_better": sum(1 for delta in score_deltas if delta < -0.01),
            "candidate_worse": sum(1 for delta in score_deltas if delta > 0.01),
            "tied": sum(1 for delta in score_deltas if abs(delta) <= 0.01),
            "top_five_gain_share": (
                round(sum(ordered[:5]) / total_gain, 3) if total_gain else None
            ),
        },
        "differing_choices": {
            "count": len(differing),
            "mean_total_delay_delta": (
                round(statistics.fmean(total_deltas), 3) if total_deltas else None
            ),
            "median_total_delay_delta": (
                round(statistics.median(total_deltas), 3) if total_deltas else None
            ),
        },
        "cpsat": cpsat,
        "top1": {
            "baseline": top1("baseline"),
            "candidate": top1("candidate"),
            "score_tied_gap_pp": round(
                top1("candidate")["score_tied_pct"]
                - top1("baseline")["score_tied_pct"],
                2,
            ),
            "states_with_multiple_best_ties": multiple_best_ties,
        },
        "by_scenario": by_scenario,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--driver-artifact",
        type=Path,
        default=settings.artifact_dir,
        help="Policy that drives the recorded trajectory (default: baseline checkpoint).",
    )
    parser.add_argument(
        "--candidate-artifact", type=Path, required=True, help="Policy to diagnose."
    )
    parser.add_argument("--seeds", type=int, nargs="+", default=[5000, 5001, 5002, 5003])
    parser.add_argument("--scenarios", nargs="*", default=None)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    driver = PPOAgent(artifact_dir=args.driver_artifact)
    candidate = PPOAgent(artifact_dir=args.candidate_artifact)
    rows = collect(
        driver=driver,
        candidate=candidate,
        seeds=args.seeds,
        scenarios=args.scenarios or T.EVAL_SCENARIOS,
    )
    result = report(rows)
    result["driver_model_version"] = driver.model_version
    result["candidate_model_version"] = candidate.model_version
    print(json.dumps(result, indent=2))
    if args.output is not None:
        args.output.write_text(json.dumps(result, indent=2))
        print(f"\nwritten to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
