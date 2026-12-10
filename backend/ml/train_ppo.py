"""Train and evaluate the PPO candidate-ranking policy.

The policy learns to pick one of several *independently validated* candidate
actions. It never invents actions and never overrides the constraint validator.
Training data comes only from synthetic simulations.

Run from the repository root:

    PYTHONPATH=backend .venv/bin/python -m ml.train_ppo

Artifacts are written to backend/ml/artifacts/:
    ppo_policy.pt     torch checkpoint (state dict + feature names)
    ppo_metrics.json  honest training/evaluation metadata used by the API
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import torch
from torch import nn
from torch.distributions import Categorical

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.domain.candidates import baseline_rank  # noqa: E402
from app.domain.pipeline import generate_recommendation  # noqa: E402
from app.domain.ppo import (  # noqa: E402
    CANDIDATE_DIM,
    CANDIDATE_FEATURE_NAMES,
    GLOBAL_DIM,
    GLOBAL_FEATURE_NAMES,
    PolicyNet,
    build_features,
    save_policy,
)
from app.domain.scenarios import SCENARIOS  # noqa: E402  (validates catalogue import)
from app.domain.state import advance, apply_action, initialise_state  # noqa: E402
from app.ingestion.feed_manager import feed_manager  # noqa: E402

# Training scenarios (Version 1.0 families). Held-out scenarios below are never
# used for training or reward shaping, so evaluation measures unseen-scenario
# behaviour rather than re-scoring the training distribution.
TRAIN_SCENARIOS = [
    "normal_traffic",
    "evening_peak",
    "single_line_meet",
    "delayed_express",
    "block_closure",
    "platform_outage",
    "priority_train",
]
HELD_OUT_SCENARIOS = [
    "double_line_overtaking",
    "junction_congestion",
    "maintenance_window",
    "cascading_delay",
    "disruption_recovery",
    "time_varying_demand",
]
EVAL_SCENARIOS = list(HELD_OUT_SCENARIOS)

MODEL_VERSION = "ppo-candidate-ranker-2.1.0"
HORIZON_MIN = 75
APPLY_MINUTES = 45
STEP_MINUTES = 15
STEPS_PER_EPISODE = 4
# Small constant penalty per decision, so the policy does not prefer extra
# steps for their own sake. It is the only non-score term in the reward.
STEP_COST = 0.01


class UnavailablePPO:
    """Stub used while generating training data; ranking is not needed."""

    available = False
    model_version = "ppo-unavailable"
    metadata: dict = {}

    def rank(self, state, conflicts, candidates):  # noqa: ANN001, ARG002
        return {
            "available": False,
            "trained": False,
            "reason": "Training data collection does not use a policy",
            "ranking": [],
            "model_version": self.model_version,
        }


@dataclass
class Transition:
    global_vector: np.ndarray
    candidate_matrix: np.ndarray
    action_index: int
    old_log_prob: float
    value: float
    reward: float
    return_value: float = 0.0
    advantage: float = 0.0


def _eligible_payload(state: dict) -> dict | None:
    # Offline evaluation must not be gated by the wall-clock age of a synthetic
    # feed that this process produces itself. See docs/REGRESSION.md.
    feed_manager.refresh_synthetic_feeds()
    payload = generate_recommendation(
        state,
        horizon_min=HORIZON_MIN,
        apply_minutes=APPLY_MINUTES,
        ppo_agent=UnavailablePPO(),  # type: ignore[arg-type]
    )
    eligible = [item for item in payload["alternatives"] if item["eligible"]]
    if len(eligible) < 2:
        return None
    return {"payload": payload, "eligible": eligible}


def _candidate_dicts(eligible: list[dict]) -> list[dict]:
    return [
        {
            "id": item["candidate_id"],
            "action": item["action"],
            "source": item["source"],
        }
        for item in eligible
    ]


def _baseline_score(eligible: list[dict]) -> float:
    scores = [
        item["score"]
        for item in eligible
        if item["action"].get("type") == "DO_NOTHING" and item["score"] is not None
    ]
    if scores:
        return float(scores[0])
    return float(np.median([item["score"] for item in eligible if item["score"] is not None]))


def _score_reward(chosen_score: float, baseline_score: float) -> float:
    """Reward a candidate purely by how much it improves the measured score.

    ``pipeline`` defines ``score = weighted_delay + residual_penalty``, and the
    residual penalty already encodes actionable conflicts by severity
    (CRITICAL is rejected before ranking, HIGH=5, MEDIUM=2, LOW=1). An earlier
    version added a second ``0.05 * residual_count`` bonus on top. That
    double-counted conflicts and, because score improvements are normalised by
    a ~300-point baseline, the bonus dominated the delay term by roughly an
    order of magnitude. The policy then learned to trade large delay increases
    for small conflict-count reductions. Keep the reward aligned with the
    score used by evaluation and promotion.
    """
    improvement = (baseline_score - chosen_score) / max(1.0, abs(baseline_score))
    return float(np.clip(improvement - STEP_COST, -2.0, 2.0))


def _reward(chosen: dict, eligible: list[dict]) -> float:
    baseline = _baseline_score(eligible)
    chosen_score = chosen["score"]
    if chosen_score is None:
        chosen_score = baseline
    return _score_reward(float(chosen_score), float(baseline))


def collect_episode(
    model: PolicyNet, scenario: str, seed: int, warmup: int, rng: random.Random
) -> list[Transition]:
    state = initialise_state(scenario, seed_override=seed)
    if warmup > 0:
        advance(state, warmup)
    transitions: list[Transition] = []
    for _ in range(STEPS_PER_EPISODE):
        if state["status"] != "RUNNING":
            break
        prepared = _eligible_payload(state)
        if prepared is None:
            advance(state, STEP_MINUTES)
            continue
        eligible = prepared["eligible"]
        payload = prepared["payload"]
        candidates = _candidate_dicts(eligible)
        global_vector, candidate_matrix = build_features(
            state, payload["conflicts"], candidates
        )
        with torch.no_grad():
            logits, value = model(
                torch.from_numpy(global_vector),
                torch.from_numpy(candidate_matrix),
            )
            distribution = Categorical(logits=logits)
            index = int(distribution.sample().item())
            log_prob = float(distribution.log_prob(torch.tensor(index)).item())
            value_estimate = float(value.item())
        chosen = eligible[index]
        reward = _reward(chosen, eligible)
        transitions.append(
            Transition(
                global_vector=global_vector,
                candidate_matrix=candidate_matrix,
                action_index=index,
                old_log_prob=log_prob,
                value=value_estimate,
                reward=reward,
            )
        )
        try:
            apply_action(state, chosen["action"])
        except Exception:  # noqa: BLE001 - a sampled action must never crash collection
            pass
        advance(state, STEP_MINUTES)
    return transitions


def _discounted_returns(transitions: list[Transition], gamma: float) -> None:
    running = 0.0
    for transition in reversed(transitions):
        running = transition.reward + gamma * running
        transition.return_value = running
    values = np.asarray([transition.value for transition in transitions])
    returns = np.asarray([transition.return_value for transition in transitions])
    advantages = returns - values
    if len(advantages) > 1:
        advantages = (advantages - advantages.mean()) / (advantages.std() + 1e-8)
    for transition, advantage in zip(transitions, advantages):
        transition.advantage = float(advantage)


Z_95 = 1.959963984540054
Z_POWER_80 = 0.8416212335729143
Z_POWER_90 = 1.2815515655446004


def _sign_test(differences: list[float] | np.ndarray) -> dict:
    """Exact two-sided sign test for paired differences.

    Robust to the heavy tails that make a mean-based interval optimistic. The
    test ignores ties (states where both policies score identically) and uses
    the exact binomial distribution, not a normal approximation.
    """
    values = np.asarray(differences, dtype=float)
    non_zero = values[values != 0]
    positive = int(np.sum(non_zero > 0))
    negative = int(np.sum(non_zero < 0))
    ties = int(values.size - non_zero.size)
    n = int(non_zero.size)
    if n == 0:
        return {
            "n": 0,
            "positive": 0,
            "negative": 0,
            "ties": ties,
            "p_value_two_sided": None,
            "favours_candidate": False,
        }
    tail = sum(math.comb(n, index) for index in range(min(positive, negative) + 1))
    p_value = min(1.0, 2.0 * tail / (2**n))
    return {
        "n": n,
        "positive": positive,
        "negative": negative,
        "ties": ties,
        "p_value_two_sided": round(p_value, 9),
        "favours_candidate": negative > positive,
    }


def _minimum_detectable_effect(
    std: float, n: int, *, alpha_z: float = Z_95, power_z: float = Z_POWER_80
) -> float | None:
    """Smallest paired mean effect detectable at the given power (two-sided)."""
    if n <= 0 or not math.isfinite(std):
        return None
    return round((alpha_z + power_z) * std / math.sqrt(n), 3)


def _paired_bootstrap_ci(
    differences: list[float] | np.ndarray,
    *,
    samples: int = 5000,
    alpha: float = 0.05,
    seed: int = 20261210,
) -> dict:
    """Bootstrap a paired mean difference and report precision diagnostics.

    ``differences`` must be paired per decision state (one value per state), not
    two independent samples. The interval is percentile-based. The function also
    reports the observed standard deviation, exact sign test, effect size and
    minimum detectable effect, so a mean improvement cannot be read as evidence
    without its uncertainty.
    """
    values = np.asarray(differences, dtype=float)
    if values.size == 0:
        return {
            "n": 0,
            "mean": None,
            "std": None,
            "std_error": None,
            "ci95_low": None,
            "ci95_high": None,
            "t_statistic": None,
            "p_value_normal_approx": None,
            "effect_size_dz": None,
            "sign_test": _sign_test(values),
            "mde_80pct_power": None,
            "mde_90pct_power": None,
            "n_for_observed_effect_80pct_power": None,
            "n_for_ci_half_width_1_point": None,
            "samples": samples,
            "alpha": alpha,
            "seed": seed,
        }
    n = int(values.size)
    mean = float(values.mean())
    std = float(values.std(ddof=1)) if n > 1 else 0.0
    std_error = std / math.sqrt(n) if n else None
    rng = np.random.default_rng(seed)
    draws = np.empty(samples)
    for index in range(samples):
        draws[index] = values[rng.integers(0, n, n)].mean()
    t_statistic = mean / std_error if std_error else None
    p_value = (
        math.erfc(abs(t_statistic) / math.sqrt(2))
        if t_statistic is not None
        else None
    )
    return {
        "n": n,
        "mean": round(mean, 3),
        "std": round(std, 3),
        "std_error": round(std_error, 3) if std_error is not None else None,
        "ci95_low": round(float(np.quantile(draws, alpha / 2)), 3),
        "ci95_high": round(float(np.quantile(draws, 1 - alpha / 2)), 3),
        "t_statistic": round(t_statistic, 3) if t_statistic is not None else None,
        "p_value_normal_approx": (
            round(p_value, 9) if p_value is not None else None
        ),
        "effect_size_dz": round(mean / std, 4) if std else None,
        "sign_test": _sign_test(values),
        "mde_80pct_power": _minimum_detectable_effect(std, n),
        "mde_90pct_power": _minimum_detectable_effect(
            std, n, power_z=Z_POWER_90
        ),
        "n_for_observed_effect_80pct_power": (
            math.ceil(((Z_95 + Z_POWER_80) * std / abs(mean)) ** 2)
            if mean
            else None
        ),
        "n_for_ci_half_width_1_point": (
            math.ceil((Z_95 * std) ** 2) if std else None
        ),
        "samples": samples,
        "alpha": alpha,
        "seed": seed,
    }


def _padded_batch(batch: list[Transition]):
    size = len(batch)
    max_candidates = max(len(item.candidate_matrix) for item in batch)
    candidate_tensor = torch.zeros(size, max_candidates, CANDIDATE_DIM)
    mask = torch.zeros(size, max_candidates, dtype=torch.bool)
    global_tensor = torch.zeros(size, GLOBAL_DIM)
    actions = torch.zeros(size, dtype=torch.long)
    old_log_probs = torch.zeros(size)
    advantages = torch.zeros(size)
    returns = torch.zeros(size)
    for row, item in enumerate(batch):
        count = len(item.candidate_matrix)
        candidate_tensor[row, :count] = torch.from_numpy(item.candidate_matrix)
        mask[row, :count] = True
        global_tensor[row] = torch.from_numpy(item.global_vector)
        actions[row] = item.action_index
        old_log_probs[row] = item.old_log_prob
        advantages[row] = item.advantage
        returns[row] = item.return_value
    return (
        global_tensor,
        candidate_tensor,
        mask,
        actions,
        old_log_probs,
        advantages,
        returns,
    )


def ppo_update(
    model: PolicyNet,
    optimizer: torch.optim.Optimizer,
    transitions: list[Transition],
    *,
    epochs: int,
    minibatch: int,
    clip: float,
    entropy_coef: float,
    value_coef: float,
    rng: random.Random,
) -> dict:
    indices = list(range(len(transitions)))
    stats = {"policy_loss": 0.0, "value_loss": 0.0, "entropy": 0.0, "batches": 0}
    for _ in range(epochs):
        rng.shuffle(indices)
        for start in range(0, len(indices), minibatch):
            batch = [transitions[index] for index in indices[start : start + minibatch]]
            (
                global_tensor,
                candidate_tensor,
                mask,
                actions,
                old_log_probs,
                advantages,
                returns,
            ) = _padded_batch(batch)
            logits, values = model(global_tensor, candidate_tensor)
            logits = logits.masked_fill(~mask, -1e9)
            log_probs = torch.log_softmax(logits, dim=1)
            new_log_probs = log_probs[torch.arange(len(batch)), actions]
            entropy = -(log_probs.exp() * log_probs).sum(dim=1).mean()
            ratio = torch.exp(new_log_probs - old_log_probs)
            surrogate = torch.minimum(
                ratio * advantages,
                torch.clamp(ratio, 1 - clip, 1 + clip) * advantages,
            )
            policy_loss = -surrogate.mean()
            value_loss = nn.functional.mse_loss(values, returns)
            loss = policy_loss + value_coef * value_loss - entropy_coef * entropy
            optimizer.zero_grad()
            loss.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 0.5)
            optimizer.step()
            stats["policy_loss"] += float(policy_loss.item())
            stats["value_loss"] += float(value_loss.item())
            stats["entropy"] += float(entropy.item())
            stats["batches"] += 1
    if stats["batches"]:
        for key in ("policy_loss", "value_loss", "entropy"):
            stats[key] = round(stats[key] / stats["batches"], 6)
    return stats


def _scenario_summary(
    rows: list[dict], scenario: str, top1_score_tied: np.ndarray
) -> dict:
    """Per-family top-1 summary for one policy's own summary block."""
    indices = [
        index for index, row in enumerate(rows) if row["scenario"] == scenario
    ]
    subset = [rows[index] for index in indices]
    return {
        "decisions": len(subset),
        "top1_pct": round(
            100 * sum(row["policy_top1_is_best"] for row in subset) / len(subset), 2
        ),
        "top1_score_tied_pct": round(
            100 * float(np.mean(top1_score_tied[indices])), 2
        ),
    }


def _paired_scenario_deltas(per_state: list[dict]) -> dict:
    """Per-family candidate-minus-reference score deltas on paired states.

    This uses the reference checkpoint's actual choice, not the separate
    ``baseline_rank`` heuristic that drives ``baseline_score`` in the summary.
    """
    result: dict[str, dict] = {}
    for family in sorted({row["scenario"] for row in per_state}):
        subset = [row for row in per_state if row["scenario"] == family]
        deltas = np.asarray(
            [row["candidate_score"] - row["reference_score"] for row in subset]
        )
        reference_scores = np.asarray([row["reference_score"] for row in subset])
        reference_mean = float(reference_scores.mean()) if len(reference_scores) else 0.0
        result[family] = {
            "decisions": len(subset),
            "mean_score_delta": round(float(deltas.mean()), 3),
            "mean_reference_score": round(reference_mean, 3),
            "relative_delta_pct": (
                round(100 * float(deltas.mean()) / reference_mean, 3)
                if reference_mean
                else None
            ),
            "candidate_better": int(np.sum(deltas < -0.01)),
            "candidate_worse": int(np.sum(deltas > 0.01)),
            "candidate_tied": int(np.sum(np.abs(deltas) <= 0.01)),
        }
    return result


def _summarise_rows(
    rows: list[dict],
    *,
    label: str,
    skipped: int,
    scenarios: list[str],
    seeds: list[int],
    inference_times: list[float],
    violation_attempts: int,
    rejected_candidates: int,
    protocol_note: str,
    include_regret_deltas: bool = False,
) -> dict:
    if not rows:
        return {
            "label": label,
            "protocol": protocol_note,
            "decisions": 0,
            "skipped": skipped,
            "scenarios": scenarios,
            "seeds": seeds,
            "note": "No evaluable decisions were produced.",
        }
    policy_scores = np.asarray([row["policy_score"] for row in rows])
    best_scores = np.asarray([row["best_score"] for row in rows])
    baseline_scores = np.asarray([row["baseline_score"] for row in rows])
    # Exact-id top-1 undercounts states where several candidates tie at the
    # best measured score. Report the tie-aware variant alongside it; regret is
    # still the promotion metric.
    top1_score_tied = np.isclose(policy_scores, best_scores, rtol=0.0, atol=1e-6)
    cpsat_rows = [row for row in rows if row["cpsat_score"] is not None]
    cpsat_scores = np.asarray([row["cpsat_score"] for row in cpsat_rows])
    cpsat_regrets = np.asarray(
        [row["cpsat_score"] - row["best_score"] for row in cpsat_rows]
    )
    summary = {
        "label": label,
        "protocol": protocol_note,
        "decisions": len(rows),
        "skipped": skipped,
        "scenarios": sorted({row["scenario"] for row in rows}),
        "seeds": seeds,
        "policy_top1_matches_measured_best_pct": round(
            100 * sum(row["policy_top1_is_best"] for row in rows) / len(rows), 2
        ),
        "policy_top1_score_tied_pct": round(
            100 * float(np.mean(top1_score_tied)), 2
        ),
        "mean_regret_vs_best": round(float(np.mean(policy_scores - best_scores)), 3),
        "median_regret_vs_best": round(
            float(np.median(policy_scores - best_scores)), 3
        ),
        "baseline_mean_regret_vs_best": round(
            float(np.mean(baseline_scores - best_scores)), 3
        ),
        "cpsat_mean_regret_vs_best": (
            round(float(np.mean(cpsat_regrets)), 3) if len(cpsat_regrets) else None
        ),
        "mean_policy_score": round(float(np.mean(policy_scores)), 3),
        "mean_baseline_score": round(float(np.mean(baseline_scores)), 3),
        "mean_cpsat_score": (
            round(float(np.mean(cpsat_scores)), 3) if len(cpsat_scores) else None
        ),
        "mean_policy_total_delay_min": round(
            float(np.mean([row["policy_delay"] for row in rows])), 2
        ),
        "mean_policy_residual_conflicts": round(
            float(np.mean([row["policy_residual"] for row in rows])), 2
        ),
        "mean_reward": round(float(np.mean([row["reward"] for row in rows])), 4),
        "mean_eligible_candidates": round(
            float(np.mean([row["eligible_candidates"] for row in rows])), 2
        ),
        "inference_time_ms_mean": round(float(np.mean(inference_times)), 4)
        if inference_times
        else None,
        "inference_time_ms_p95": round(
            float(np.percentile(inference_times, 95)), 4
        )
        if inference_times
        else None,
        "violation_attempts": violation_attempts,
        "candidate_filter_rejections": rejected_candidates,
        "per_scenario": {
            scenario: _scenario_summary(rows, scenario, top1_score_tied)
            for scenario in sorted({row["scenario"] for row in rows})
        },
        "measurement_note": (
            "All evaluation values are measured on synthetic cloned simulations. "
            "Scores are weighted delay plus residual-conflict penalty; lower is better. "
            "Regret is the chosen score minus the best measured eligible score at the "
            "same state. The strict top-1 metric requires the exact candidate id; "
            "policy_top1_score_tied_pct counts any candidate whose measured score ties "
            "the best, which is the fairer comparison when actions are operationally "
            "equivalent. Violation attempts are actions the policy selected that failed "
            "the independent validator; candidates are filtered before ranking, so this "
            "should be zero. Mean score fields are descriptive and the CP-SAT mean covers "
            "only states where a CP-SAT candidate existed; compare regret instead. "
            "The baseline_* fields refer to the separate baseline_rank heuristic, not "
            "to the PPO reference checkpoint; paired comparisons use the reference block."
        ),
    }
    if include_regret_deltas:
        summary["regret_deltas_vs_best"] = [
            round(float(value), 3) for value in (policy_scores - best_scores)
        ]
    return summary


def _evaluate_model(
    model: PolicyNet,
    *,
    seeds: list[int],
    scenarios: list[str],
    label: str,
) -> dict:
    """Deterministic greedy evaluation of one policy driving its own rollout."""
    model.eval()
    rows: list[dict] = []
    skipped = 0
    inference_times: list[float] = []
    violation_attempts = 0
    rejected_candidates = 0
    with torch.no_grad():
        for scenario in scenarios:
            for seed in seeds:
                state = initialise_state(scenario, seed_override=seed)
                warmup = 5 + (seed % 10)
                advance(state, warmup)
                for _ in range(STEPS_PER_EPISODE):
                    if state["status"] != "RUNNING":
                        break
                    prepared = _eligible_payload(state)
                    if prepared is None:
                        skipped += 1
                        advance(state, STEP_MINUTES)
                        continue
                    eligible = prepared["eligible"]
                    payload = prepared["payload"]
                    rejected_candidates += sum(
                        1 for item in payload["alternatives"] if not item["eligible"]
                    )
                    candidates = _candidate_dicts(eligible)
                    global_vector, candidate_matrix = build_features(
                        state, payload["conflicts"], candidates
                    )
                    started = time.perf_counter()
                    logits, _ = model(
                        torch.from_numpy(global_vector),
                        torch.from_numpy(candidate_matrix),
                    )
                    index = int(torch.argmax(logits).item())
                    inference_times.append((time.perf_counter() - started) * 1000)
                    chosen = eligible[index]
                    if not chosen.get("eligible", False):
                        violation_attempts += 1
                    best = min(
                        (item for item in eligible if item["score"] is not None),
                        key=lambda item: item["score"],
                    )
                    baseline_choice = baseline_rank(candidates)[0]["id"]
                    baseline_item = next(
                        item for item in eligible if item["candidate_id"] == baseline_choice
                    )
                    cpsat_item = next(
                        (
                            item
                            for item in eligible
                            if item["action"].get("type") == "SCHEDULE"
                        ),
                        None,
                    )
                    rows.append(
                        {
                            "scenario": scenario,
                            "seed": seed,
                            "policy_score": float(chosen["score"]),
                            "best_score": float(best["score"]),
                            "baseline_score": float(baseline_item["score"]),
                            "cpsat_score": (
                                float(cpsat_item["score"]) if cpsat_item else None
                            ),
                            "policy_top1_is_best": chosen["candidate_id"]
                            == best["candidate_id"],
                            "policy_delay": float(
                                chosen["expected_outcome"]["total_delay_min"] or 0
                            ),
                            "policy_residual": len(
                                chosen["expected_outcome"]["residual_conflicts"]
                            ),
                            "reward": _reward(chosen, eligible),
                            "eligible_candidates": len(eligible),
                        }
                    )
                    try:
                        apply_action(state, chosen["action"])
                    except Exception:  # noqa: BLE001
                        pass
                    advance(state, STEP_MINUTES)
    model.train()
    return _summarise_rows(
        rows,
        label=label,
        skipped=skipped,
        scenarios=scenarios,
        seeds=seeds,
        inference_times=inference_times,
        violation_attempts=violation_attempts,
        rejected_candidates=rejected_candidates,
        protocol_note=(
            "Independent rollout: this policy drives its own trajectory, so future "
            "states can differ between policies."
        ),
    )


def _record_candidate(item: dict) -> dict:
    return {
        "candidate_id": item["candidate_id"],
        "score": float(item["score"]),
        "source": item["source"],
        "action_type": item["action"].get("type"),
        "total_delay_min": float(item["expected_outcome"]["total_delay_min"] or 0),
        "residual": len(item["expected_outcome"]["residual_conflicts"]),
    }


def _record_rollout(
    *, driver: PolicyNet | None, seeds: list[int], scenarios: list[str]
) -> tuple[list[dict], int, int]:
    """Record decision states from a driver policy.

    The same records are then used to score every policy, so the comparison is
    made on identical states. Using the reference checkpoint as the driver
    keeps the evaluation distribution close to the deployed baseline.
    """
    records: list[dict] = []
    skipped = 0
    rejected_candidates = 0
    if driver is not None:
        driver.eval()
    with torch.no_grad():
        for scenario in scenarios:
            for seed in seeds:
                state = initialise_state(scenario, seed_override=seed)
                advance(state, 5 + (seed % 10))
                for step in range(STEPS_PER_EPISODE):
                    if state["status"] != "RUNNING":
                        break
                    prepared = _eligible_payload(state)
                    if prepared is None:
                        skipped += 1
                        advance(state, STEP_MINUTES)
                        continue
                    eligible = prepared["eligible"]
                    payload = prepared["payload"]
                    rejected_candidates += sum(
                        1 for item in payload["alternatives"] if not item["eligible"]
                    )
                    candidates = _candidate_dicts(eligible)
                    global_vector, candidate_matrix = build_features(
                        state, payload["conflicts"], candidates
                    )
                    baseline_choice = baseline_rank(candidates)[0]["id"]
                    if driver is not None:
                        logits, _ = driver(
                            torch.from_numpy(global_vector),
                            torch.from_numpy(candidate_matrix),
                        )
                        chosen = eligible[int(torch.argmax(logits).item())]
                    else:
                        chosen = next(
                            item
                            for item in eligible
                            if item["candidate_id"] == baseline_choice
                        )
                    records.append(
                        {
                            "scenario": scenario,
                            "seed": seed,
                            "step": step,
                            "global_vector": np.asarray(global_vector, dtype=np.float32),
                            "candidate_matrix": np.asarray(candidate_matrix, dtype=np.float32),
                            "candidates": [_record_candidate(item) for item in eligible],
                            "baseline_choice": baseline_choice,
                        }
                    )
                    try:
                        apply_action(state, chosen["action"])
                    except Exception:  # noqa: BLE001
                        pass
                    advance(state, STEP_MINUTES)
    return records, skipped, rejected_candidates


def _reward_from_record(chosen: dict, candidates: list[dict]) -> float:
    do_nothing = next(
        (item for item in candidates if item["action_type"] == "DO_NOTHING"), None
    )
    scores = [item["score"] for item in candidates if item["score"] is not None]
    baseline = do_nothing["score"] if do_nothing else float(np.median(scores))
    return _score_reward(float(chosen["score"]), float(baseline))


def _score_records(
    records: list[dict],
    model: PolicyNet,
    *,
    label: str,
    seeds: list[int],
    scenarios: list[str],
) -> dict:
    """Score one policy on a fixed set of recorded decision states."""
    model.eval()
    rows: list[dict] = []
    inference_times: list[float] = []
    with torch.no_grad():
        for record in records:
            started = time.perf_counter()
            logits, _ = model(
                torch.from_numpy(record["global_vector"]),
                torch.from_numpy(record["candidate_matrix"]),
            )
            inference_times.append((time.perf_counter() - started) * 1000)
            candidates = record["candidates"]
            chosen = candidates[int(torch.argmax(logits).item())]
            best = min(candidates, key=lambda item: item["score"])
            baseline_item = next(
                item
                for item in candidates
                if item["candidate_id"] == record["baseline_choice"]
            )
            cpsat_item = next(
                (item for item in candidates if item["action_type"] == "SCHEDULE"),
                None,
            )
            rows.append(
                {
                    "scenario": record["scenario"],
                    "seed": record["seed"],
                    "step": record["step"],
                    "policy_score": chosen["score"],
                    "best_score": best["score"],
                    "baseline_score": baseline_item["score"],
                    "cpsat_score": cpsat_item["score"] if cpsat_item else None,
                    "policy_top1_is_best": chosen["candidate_id"] == best["candidate_id"],
                    "policy_delay": chosen["total_delay_min"],
                    "policy_residual": chosen["residual"],
                    "reward": _reward_from_record(chosen, candidates),
                    "eligible_candidates": len(candidates),
                }
            )
    summary = _summarise_rows(
        rows,
        label=label,
        skipped=0,
        scenarios=scenarios,
        seeds=seeds,
        inference_times=inference_times,
        violation_attempts=0,
        rejected_candidates=0,
        protocol_note=(
            "Paired evaluation: every policy is scored on the exact same recorded "
            "decision states, produced by a single driver policy."
        ),
        include_regret_deltas=True,
    )
    # Kept out of the public summary; evaluate() uses it to build the auditable
    # per-state table and then removes it.
    summary["_rows"] = rows
    return summary



def evaluate(
    model: PolicyNet,
    *,
    seeds: list[int],
    scenarios: list[str] | None = None,
    reference_model: PolicyNet | None = None,
    reference_label: str = "reference",
) -> dict:
    """Evaluate on held-out scenarios by default.

    Two protocols are reported:

    * ``independent`` — each policy drives its own trajectory, measuring
      end-to-end behaviour (states can diverge after the first decision).
    * ``paired_comparison`` — one driver records decision states and every
      policy is scored on those exact states, which is the fair basis for a
      promotion decision.

    ``reference_model`` must be supplied for a paired comparison. No artifact
    is overwritten by this function.
    """
    eval_scenarios = list(scenarios or EVAL_SCENARIOS)
    evaluation = _evaluate_model(
        model,
        seeds=seeds,
        scenarios=eval_scenarios,
        label="candidate",
    )
    evaluation["independent"] = evaluation.copy()
    if reference_model is not None:
        reference = _evaluate_model(
            reference_model,
            seeds=seeds,
            scenarios=eval_scenarios,
            label=reference_label,
        )
        evaluation["reference"] = reference
        records, skipped, rejected = _record_rollout(
            driver=reference_model, seeds=seeds, scenarios=eval_scenarios
        )
        candidate_paired = _score_records(
            records,
            model,
            label="candidate",
            seeds=seeds,
            scenarios=eval_scenarios,
        )
        reference_paired = _score_records(
            records,
            reference_model,
            label=reference_label,
            seeds=seeds,
            scenarios=eval_scenarios,
        )
        candidate_regret = candidate_paired.get("mean_regret_vs_best")
        reference_regret = reference_paired.get("mean_regret_vs_best")
        candidate_deltas = candidate_paired.pop("regret_deltas_vs_best", [])
        reference_deltas = reference_paired.pop("regret_deltas_vs_best", [])
        candidate_rows = candidate_paired.pop("_rows", [])
        reference_rows = reference_paired.pop("_rows", [])
        paired_ok = (
            candidate_paired.get("decisions", 0) > 0
            and reference_paired.get("decisions", 0) > 0
            and candidate_regret is not None
            and reference_regret is not None
        )
        paired_differences = (
            [
                float(candidate) - float(reference)
                for candidate, reference in zip(candidate_deltas, reference_deltas)
            ]
            if paired_ok and len(candidate_deltas) == len(reference_deltas)
            else []
        )
        regret_difference = _paired_bootstrap_ci(paired_differences)
        sign_test = regret_difference["sign_test"]
        sign_test_ok = bool(
            sign_test["n"] < 10
            or (
                sign_test["favours_candidate"]
                and sign_test["p_value_two_sided"] is not None
                and sign_test["p_value_two_sided"] < 0.05
            )
        )
        ci_excludes_zero = bool(
            regret_difference["ci95_high"] is not None
            and regret_difference["ci95_high"] < 0
        )
        credible_improvement = bool(paired_ok and ci_excludes_zero and sign_test_ok)
        per_state = (
            [
                {
                    "scenario": candidate["scenario"],
                    "seed": candidate["seed"],
                    "step": candidate["step"],
                    "candidate_score": round(float(candidate["policy_score"]), 3),
                    "reference_score": round(float(reference["policy_score"]), 3),
                    "best_score": round(float(candidate["best_score"]), 3),
                    "candidate_regret": round(
                        float(candidate["policy_score"] - candidate["best_score"]), 3
                    ),
                    "reference_regret": round(
                        float(reference["policy_score"] - reference["best_score"]), 3
                    ),
                }
                for candidate, reference in zip(candidate_rows, reference_rows)
            ]
            if paired_ok
            and len(candidate_rows) == len(reference_rows)
            and candidate_rows
            else []
        )
        deterministic_items = [
            min(record["candidates"], key=lambda item: item["score"])
            for record in records
        ]
        deterministic_selection = {
            "definition": (
                "The pipeline's primary recommendation sorts eligible candidates "
                "by measured score and selects the minimum. It therefore attains "
                "zero regret on these states and is the ceiling for this objective."
            ),
            "mean_score": (
                round(float(np.mean([item["score"] for item in deterministic_items])), 3)
                if deterministic_items
                else None
            ),
            "mean_total_delay_min": (
                round(
                    float(
                        np.mean(
                            [item["total_delay_min"] for item in deterministic_items]
                        )
                    ),
                    2,
                )
                if deterministic_items
                else None
            ),
            "mean_residual_conflicts": (
                round(
                    float(np.mean([item["residual"] for item in deterministic_items])), 2
                )
                if deterministic_items
                else None
            ),
            "mean_regret_vs_best": 0.0,
        }
        evaluation["paired_comparison"] = {
            "protocol": "same recorded states, single driver policy",
            "driver": reference_label,
            "states_recorded": len(records),
            "skipped": skipped,
            "candidate_filter_rejections": rejected,
            "candidate": candidate_paired,
            "reference": reference_paired,
            "regret_delta_vs_reference": (
                round(float(reference_regret) - float(candidate_regret), 3)
                if paired_ok
                else None
            ),
            "regret_difference_vs_reference": {
                "definition": (
                    "candidate regret minus reference regret; negative means the "
                    "candidate is better"
                ),
                **regret_difference,
                "ci_excludes_zero": ci_excludes_zero,
                "sign_test_ok": sign_test_ok,
                "credible_improvement": credible_improvement,
            },
            "deterministic_selection": deterministic_selection,
            "per_scenario_delta_vs_reference": _paired_scenario_deltas(per_state),
            "per_state": per_state,
            "top1_delta_vs_reference": (
                round(
                    candidate_paired["policy_top1_matches_measured_best_pct"]
                    - reference_paired["policy_top1_matches_measured_best_pct"],
                    2,
                )
                if paired_ok
                else None
            ),
            "same_states": True,
        }
        # Promotion evidence uses the paired protocol only. A lower mean alone is
        # not enough: the bootstrap interval must exclude zero.
        evaluation["improvement_demonstrated"] = credible_improvement
        evaluation["promotion_evidence"] = {
            "metric": "paired mean regret vs best (lower is better)",
            "candidate": candidate_regret,
            "reference": reference_regret,
            "regret_difference_ci95": [
                regret_difference["ci95_low"],
                regret_difference["ci95_high"],
            ],
            "sign_test_p_value": regret_difference["sign_test"]["p_value_two_sided"],
            "minimum_detectable_effect_80pct_power": regret_difference[
                "mde_80pct_power"
            ],
            "credible_improvement": credible_improvement,
            "improvement_demonstrated": credible_improvement,
            "note": (
                "A candidate may only replace the deployed checkpoint when the "
                "paired regret difference is negative, its 95% bootstrap "
                "confidence interval excludes zero, and (when there are at least "
                "10 non-tied pairs) an exact sign test favours the candidate at "
                "p < 0.05. The deterministic selection already attains zero "
                "regret under this objective and is reported as the ceiling."
            ),
        }
    evaluation["held_out_scenarios"] = list(scenarios or EVAL_SCENARIOS)
    evaluation["train_scenarios"] = list(TRAIN_SCENARIOS)
    evaluation["leakage_check"] = {
        "train_and_eval_disjoint": not bool(
            set(TRAIN_SCENARIOS) & set(scenarios or EVAL_SCENARIOS)
        ),
        "note": (
            "Held-out scenarios are never used for training or reward shaping. "
            "Different seeds alone would measure stability, not generalisation."
        ),
    }
    return evaluation


def _assess_promotion(evaluation: dict) -> dict:
    """Engineering promotion gate; never overwrites an artifact automatically."""
    paired = evaluation.get("paired_comparison") or {}
    candidate = paired.get("candidate") or {}
    reference = paired.get("reference") or {}
    difference = paired.get("regret_difference_vs_reference") or {}
    deterministic = paired.get("deterministic_selection") or {}
    reasons: list[str] = []

    if not evaluation.get("improvement_demonstrated"):
        low = difference.get("ci95_low")
        high = difference.get("ci95_high")
        if low == 0 and high == 0:
            reasons.append(
                "Paired regret is identical to the reference; no improvement."
            )
        elif high is not None and high >= 0:
            reasons.append(
                "Paired regret improvement is not statistically credible at 95% "
                f"(candidate-minus-reference difference CI {low} to {high} "
                "includes zero)."
            )
        elif not difference.get("sign_test_ok", True):
            sign_test = difference.get("sign_test") or {}
            reasons.append(
                "Paired regret CI excludes zero, but the exact sign test does not "
                f"favour the candidate ({sign_test.get('positive')} states worse, "
                f"{sign_test.get('negative')} better, p="
                f"{sign_test.get('p_value_two_sided')})."
            )
        else:
            reasons.append("Paired mean regret did not improve.")

    candidate_delay = candidate.get("mean_policy_total_delay_min")
    reference_delay = reference.get("mean_policy_total_delay_min")
    if (
        candidate_delay is not None
        and reference_delay not in (None, 0)
        and candidate_delay > float(reference_delay) * 1.05
    ):
        reasons.append(
            f"Mean measured delay rose from {reference_delay} to "
            f"{candidate_delay} minutes (more than the 5% materiality threshold)."
        )

    candidate_score = candidate.get("mean_policy_score")
    deterministic_score = deterministic.get("mean_score")
    if (
        candidate_score is not None
        and deterministic_score not in (None, 0)
        and candidate_score > float(deterministic_score) * 1.05
    ):
        reasons.append(
            f"Candidate mean score {candidate_score} is more than 5% above the "
            f"pipeline's deterministic selection {deterministic_score}."
        )

    family_regressions = []
    for family, stats in (paired.get("per_scenario_delta_vs_reference") or {}).items():
        relative = stats.get("relative_delta_pct")
        if relative is not None and relative > 5.0:
            family_regressions.append(
                (family, relative, stats.get("mean_score_delta"))
            )
    if family_regressions:
        detail = "; ".join(
            f"{family} +{relative:.2f}% ({delta:+.2f} points)"
            for family, relative, delta in family_regressions
        )
        reasons.append(
            "Mean measured score regressed by more than 5% in "
            f"{len(family_regressions)} held-out scenario families: {detail}."
        )

    candidate_inference = candidate.get("inference_time_ms_mean")
    reference_inference = reference.get("inference_time_ms_mean")
    if (
        candidate_inference
        and reference_inference
        and candidate_inference > float(reference_inference) * 3
    ):
        reasons.append(
            f"Mean inference time rose from {reference_inference} to "
            f"{candidate_inference} ms."
        )

    deterministic_margin_pct = (
        round(100 * (candidate_score / deterministic_score - 1), 3)
        if candidate_score is not None and deterministic_score not in (None, 0)
        else None
    )
    return {
        "decision": "PROMOTE" if not reasons else "DO_NOT_PROMOTE",
        "baseline_checkpoint_replaced": False,
        "recommended": not reasons,
        "reasons": reasons or ["All promotion checks passed."],
        "evidence": {
            "paired_states": difference.get("n"),
            "regret_difference_mean": difference.get("mean"),
            "regret_difference_ci95": [
                difference.get("ci95_low"),
                difference.get("ci95_high"),
            ],
            "sign_test_p_value": (difference.get("sign_test") or {}).get(
                "p_value_two_sided"
            ),
            "effect_size_dz": difference.get("effect_size_dz"),
            "minimum_detectable_effect_80pct_power": difference.get(
                "mde_80pct_power"
            ),
            "deterministic_margin_pct": deterministic_margin_pct,
        },
        "thresholds": {
            "paired_regret": (
                "strictly lower than reference, with a 95% bootstrap confidence "
                "interval that excludes zero"
            ),
            "sign_test": (
                "exact sign test favours the candidate at p < 0.05 when there are "
                "at least 10 non-tied pairs"
            ),
            "mean_delay": "no more than 5% above reference",
            "mean_score_vs_deterministic_selection": (
                "no more than 5% above the pipeline's deterministic selection"
            ),
            "per_family_score_regression": (
                "no held-out family more than 5% above its reference mean score"
            ),
            "mean_inference_ms": "no more than 3x reference",
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Train the RAILGORITHM PPO ranker")
    parser.add_argument("--iterations", type=int, default=6)
    parser.add_argument("--episodes-per-iteration", type=int, default=20)
    parser.add_argument("--epochs", type=int, default=4)
    parser.add_argument("--minibatch", type=int, default=64)
    parser.add_argument("--lr", type=float, default=3e-4)
    parser.add_argument("--gamma", type=float, default=0.95)
    parser.add_argument("--clip", type=float, default=0.2)
    parser.add_argument("--entropy-coef", type=float, default=0.01)
    parser.add_argument("--value-coef", type=float, default=0.5)
    parser.add_argument("--seed", type=int, default=20261121)
    parser.add_argument("--output", type=Path, default=settings.artifact_dir)
    parser.add_argument(
        "--eval-seeds", type=int, nargs="+", default=[5000, 5001, 5002, 5003]
    )
    parser.add_argument("--eval-scenarios", nargs="*", default=None)
    parser.add_argument(
        "--reference-artifact",
        type=Path,
        default=None,
        help="Directory containing the baseline ppo_policy.pt for a same-state comparison.",
    )
    args = parser.parse_args()

    random.seed(args.seed)
    np.random.seed(args.seed)
    torch.manual_seed(args.seed)
    rng = random.Random(args.seed)

    model = PolicyNet()
    optimizer = torch.optim.Adam(model.parameters(), lr=args.lr)
    started = time.time()
    history: list[dict] = []
    total_transitions = 0

    for iteration in range(1, args.iterations + 1):
        transitions: list[Transition] = []
        episode_batches: list[list[Transition]] = []
        for episode in range(args.episodes_per_iteration):
            scenario = TRAIN_SCENARIOS[(iteration * args.episodes_per_iteration + episode) % len(TRAIN_SCENARIOS)]
            seed = 1000 + iteration * 100 + episode
            warmup = rng.randint(0, 20)
            episode_transitions = collect_episode(model, scenario, seed, warmup, rng)
            if episode_transitions:
                episode_batches.append(episode_transitions)
                transitions.extend(episode_transitions)
        if not transitions:
            continue
        for episode_transitions in episode_batches:
            _discounted_returns(episode_transitions, args.gamma)
        stats = ppo_update(
            model,
            optimizer,
            transitions,
            epochs=args.epochs,
            minibatch=args.minibatch,
            clip=args.clip,
            entropy_coef=args.entropy_coef,
            value_coef=args.value_coef,
            rng=rng,
        )
        total_transitions += len(transitions)
        history.append(
            {
                "iteration": iteration,
                "transitions": len(transitions),
                **stats,
            }
        )
        print(
            f"iteration {iteration}/{args.iterations}: "
            f"transitions={len(transitions)} "
            f"policy_loss={stats['policy_loss']:.4f} "
            f"value_loss={stats['value_loss']:.4f} "
            f"entropy={stats['entropy']:.4f}",
            flush=True,
        )

    reference_model = None
    reference_metrics = None
    if args.reference_artifact is not None:
        from app.domain.ppo import PPOAgent

        reference_agent = PPOAgent(artifact_dir=args.reference_artifact)
        if reference_agent.available:
            reference_model = reference_agent.model
            reference_metrics = reference_agent.metadata.get("evaluation", {})
    evaluation = evaluate(
        model,
        seeds=args.eval_seeds,
        scenarios=args.eval_scenarios,
        reference_model=reference_model,
        reference_label="baseline_v1",
    )
    if reference_metrics is not None:
        evaluation["reference_artifact_metrics"] = reference_metrics

    # Promotion is an engineering decision, never an automatic overwrite.
    assessment = _assess_promotion(evaluation)
    evaluation["promotion_assessment"] = assessment
    promotion_recommended = assessment["recommended"]
    promotion_reasons = assessment["reasons"]

    metadata = {
        "trained": True,
        "status": "TRAINED_AND_EVALUATED",
        "model_version": MODEL_VERSION,
        "trained_at": datetime.now(timezone.utc).isoformat(),
        "training_data": "Synthetic scenarios only; no real railway data.",
        "evaluation_protocol": (
            "Held-out scenarios (never used for training or reward shaping) with "
            "multiple fixed seeds; deterministic greedy action selection."
        ),
        "observation_space": (
            f"{GLOBAL_DIM} global features + {CANDIDATE_DIM} features per candidate"
        ),
        "action_space": "Select one of K independently validated candidate actions",
        "reward_design": (
            "Normalised improvement in the measured score (weighted delay plus the "
            "severity-weighted residual-conflict penalty) relative to the "
            "no-intervention candidate, minus a small step cost. Conflicts are "
            "counted once, through the score."
        ),
        "global_feature_names": GLOBAL_FEATURE_NAMES,
        "candidate_feature_names": CANDIDATE_FEATURE_NAMES,
        "training_config": {
            "iterations": args.iterations,
            "episodes_per_iteration": args.episodes_per_iteration,
            "steps_per_episode": STEPS_PER_EPISODE,
            "step_minutes": STEP_MINUTES,
            "ppo_epochs": args.epochs,
            "minibatch": args.minibatch,
            "learning_rate": args.lr,
            "gamma": args.gamma,
            "clip": args.clip,
            "entropy_coef": args.entropy_coef,
            "value_coef": args.value_coef,
            "seed": args.seed,
            "train_scenarios": TRAIN_SCENARIOS,
            "train_seeds": "1000 + iteration*100 + episode",
            "eval_scenarios": evaluation.get("held_out_scenarios"),
            "eval_seeds": args.eval_seeds,
        },
        "episodes": args.iterations * args.episodes_per_iteration,
        "transitions": total_transitions,
        "training_seconds": round(time.time() - started, 1),
        "history": history,
        "evaluation": evaluation,
        "limitations": [
            "Trained and evaluated only on synthetic simulation data.",
            "The policy ranks pre-validated candidates; it cannot create or execute actions.",
            "Policy probabilities are sampling scores, not calibrated operational confidence.",
            "Evaluation uses held-out scenario families, but the held-out set is still "
            "small and synthetic; it is not evidence of real-world generalisation.",
            "Lower scores are better; regret is the comparable metric. Operational decisions remain human.",
            "This candidate artifact must not replace the baseline checkpoint unless "
            "the paired regret improvement is statistically credible and its mean "
            "score is not materially above the pipeline's deterministic selection.",
        ],
        "promotion": {
            "baseline_checkpoint_replaced": False,
            "recommended": promotion_recommended,
            "reasons": promotion_reasons or ["All promotion checks passed."],
            "rule": (
                "Replace backend/ml/artifacts/ppo_policy.pt only if (1) the 95% "
                "paired bootstrap interval of the regret difference excludes zero, "
                "(2) the exact sign test favours the candidate at p < 0.05 when "
                "there are at least 10 non-tied pairs, (3) mean measured delay "
                "does not rise by more than 5% versus the reference, (4) mean "
                "score is not more than 5% above the pipeline's deterministic "
                "selection (the zero-regret ceiling for this objective), (5) no "
                "held-out family regresses more than 5%, and (6) inference time "
                "stays acceptable. Promotion always requires engineering review "
                "and never happens automatically."
            ),
        },
    }

    args.output.mkdir(parents=True, exist_ok=True)
    # The checkpoint embeds metadata but no consumer reads it; keep the large
    # per-state audit table in the JSON report only.
    checkpoint_metadata = json.loads(json.dumps(metadata))
    checkpoint_metadata.get("evaluation", {}).get(
        "paired_comparison", {}
    ).pop("per_state", None)
    save_policy(model, args.output / "ppo_policy.pt", checkpoint_metadata)
    (args.output / "ppo_metrics.json").write_text(json.dumps(metadata, indent=2))
    print(json.dumps(evaluation, indent=2))
    print(f"Saved artifacts to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
