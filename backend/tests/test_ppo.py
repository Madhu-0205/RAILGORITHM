"""PPO policy: feature engineering, honest unavailability and inference."""
from __future__ import annotations

import json

import pytest

torch = pytest.importorskip("torch")

from app.domain.candidates import generate_candidates  # noqa: E402
from app.domain.conflicts import detect_conflicts  # noqa: E402
from app.domain.ppo import (  # noqa: E402
    CANDIDATE_DIM,
    GLOBAL_DIM,
    INPUT_DIM,
    PPOAgent,
    PolicyNet,
    build_features,
    save_policy,
)
from app.domain.state import advance, initialise_state  # noqa: E402


def _candidates(scenario: str = "single_line_meet"):
    state = initialise_state(scenario)
    advance(state, 2)
    conflicts = detect_conflicts(state)
    return state, conflicts, generate_candidates(state, conflicts)


def test_feature_dimensions_match_declared_space():
    state, conflicts, candidates = _candidates()
    global_vector, candidate_matrix = build_features(state, conflicts, candidates)
    assert global_vector.shape == (GLOBAL_DIM,)
    assert candidate_matrix.shape == (len(candidates), CANDIDATE_DIM)
    assert INPUT_DIM == GLOBAL_DIM + CANDIDATE_DIM


def test_untrained_agent_reports_unavailable(tmp_path):
    agent = PPOAgent(artifact_dir=tmp_path)
    assert agent.available is False
    result = agent.rank(*_candidates())
    assert result["available"] is False
    assert result["ranking"] == []
    assert "PPO" in result["disclaimer"] or "PPO" in result["reason"]


def test_metadata_marked_untrained_is_not_loaded(tmp_path):
    model = PolicyNet()
    save_policy(model, tmp_path / "ppo_policy.pt", {"trained": False})
    (tmp_path / "ppo_metrics.json").write_text(json.dumps({"trained": False}))
    agent = PPOAgent(artifact_dir=tmp_path)
    assert agent.available is False
    assert "untrained" in agent.reason.lower()


def test_trained_artifact_ranks_all_candidates(tmp_path):
    model = PolicyNet()
    metadata = {
        "trained": True,
        "model_version": "ppo-test-1",
        "evaluation": {"note": "synthetic test artifact"},
    }
    save_policy(model, tmp_path / "ppo_policy.pt", metadata)
    (tmp_path / "ppo_metrics.json").write_text(json.dumps(metadata))
    agent = PPOAgent(artifact_dir=tmp_path)
    assert agent.available is True
    assert agent.model_version == "ppo-test-1"
    state, conflicts, candidates = _candidates()
    result = agent.rank(state, conflicts, candidates)
    assert result["available"] is True
    assert result["trained"] is True
    assert len(result["ranking"]) == len(candidates)
    assert {entry["candidate_id"] for entry in result["ranking"]} == {
        candidate["id"] for candidate in candidates
    }
    probabilities = [entry["policy_probability"] for entry in result["ranking"]]
    assert abs(sum(probabilities) - 1.0) < 1e-4
    assert "not calibrated" in result["disclaimer"]


def test_paired_evaluation_scores_identical_states():
    from ml.train_ppo import PolicyNet, evaluate

    candidate = PolicyNet()
    reference = PolicyNet()
    result = evaluate(
        candidate,
        seeds=[5000],
        scenarios=["double_line_overtaking"],
        reference_model=reference,
        reference_label="baseline",
    )
    paired = result["paired_comparison"]
    assert paired["same_states"] is True
    assert paired["states_recorded"] > 0
    assert paired["candidate"]["decisions"] == paired["reference"]["decisions"]
    assert paired["candidate"]["decisions"] == paired["states_recorded"]
    assert "improvement_demonstrated" in result
    assert result["leakage_check"]["train_and_eval_disjoint"] is True


def test_corrupt_artifact_degrades_safely(tmp_path):
    (tmp_path / "ppo_policy.pt").write_bytes(b"not a checkpoint")
    (tmp_path / "ppo_metrics.json").write_text(json.dumps({"trained": True}))
    agent = PPOAgent(artifact_dir=tmp_path)
    assert agent.available is False
    assert "could not be loaded" in agent.reason


def _reward_item(score: float, action_type: str = "HOLD", residual: int = 0) -> dict:
    return {
        "score": score,
        "action": {"type": action_type},
        "expected_outcome": {
            "residual_conflicts": [{"severity": "HIGH"} for _ in range(residual)]
        },
    }


def test_ppo_reward_counts_conflicts_once_through_the_score():
    """Regression: the reward must not add residual conflicts a second time.

    ``pipeline`` already folds the severity-weighted residual-conflict penalty
    into ``score``. The previous reward added ``0.05 * residual_count`` on top,
    which dominated the normalised delay improvement and trained the policy to
    accept large delay increases for small conflict reductions.
    """
    from ml.train_ppo import STEP_COST, _reward

    baseline = _reward_item(300.0, "DO_NOTHING", residual=10)
    clean = _reward_item(250.0, "HOLD", residual=0)
    conflicted = _reward_item(250.0, "HOLD", residual=5)
    eligible = [baseline, clean, conflicted]

    assert _reward(clean, eligible) == pytest.approx(_reward(conflicted, eligible))
    assert _reward(clean, eligible) == pytest.approx((300.0 - 250.0) / 300.0 - STEP_COST)

    better = _reward_item(200.0, "HOLD", residual=0)
    assert _reward(better, eligible) > _reward(clean, eligible)


def test_ppo_reward_prefers_lowest_score_over_fewest_conflicts():
    """Regression for the candidate checkpoint's delay/conflict trade-off."""
    from ml.train_ppo import _reward

    baseline = _reward_item(330.0, "DO_NOTHING", residual=10)
    lowest_score = _reward_item(280.0, "HOLD", residual=6)
    fewest_conflicts = _reward_item(320.0, "SCHEDULE", residual=0)
    eligible = [baseline, lowest_score, fewest_conflicts]

    assert _reward(lowest_score, eligible) > _reward(fewest_conflicts, eligible)


def test_summarise_rows_reports_score_tied_top1_separately():
    """Strict top-1 must not hide operationally equivalent score ties."""
    from ml.train_ppo import _summarise_rows

    base = {
        "scenario": "s",
        "seed": 1,
        "best_score": 10.0,
        "baseline_score": 10.0,
        "cpsat_score": None,
        "policy_delay": 0.0,
        "policy_residual": 0,
        "reward": 0.0,
        "eligible_candidates": 2,
    }
    rows = [
        {**base, "policy_score": 10.0, "policy_top1_is_best": False},
        {**base, "policy_score": 20.0, "policy_top1_is_best": False},
    ]
    result = _summarise_rows(
        rows,
        label="test",
        skipped=0,
        scenarios=["s"],
        seeds=[1],
        inference_times=[0.1],
        violation_attempts=0,
        rejected_candidates=0,
        protocol_note="test",
    )
    assert result["policy_top1_matches_measured_best_pct"] == 0.0
    assert result["policy_top1_score_tied_pct"] == 50.0
    assert result["per_scenario"]["s"]["top1_pct"] == 0.0
    assert result["per_scenario"]["s"]["top1_score_tied_pct"] == 50.0


def test_ppo_record_reward_matches_live_reward():
    from ml.train_ppo import _reward, _reward_from_record

    live = [
        _reward_item(300.0, "DO_NOTHING"),
        _reward_item(250.0, "HOLD"),
    ]
    records = [
        {"action_type": "DO_NOTHING", "score": 300.0, "residual": 10},
        {"action_type": "HOLD", "score": 250.0, "residual": 0},
    ]

    assert _reward_from_record(records[1], records) == pytest.approx(
        _reward(live[1], live)
    )


def test_paired_bootstrap_ci_reports_precision_diagnostics():
    from ml.train_ppo import _paired_bootstrap_ci

    empty = _paired_bootstrap_ci([])
    assert empty["n"] == 0
    assert empty["mean"] is None
    assert empty["ci95_low"] is None
    assert empty["ci95_high"] is None
    assert empty["mde_80pct_power"] is None

    clear = _paired_bootstrap_ci([-5.0] * 30)
    assert clear["n"] == 30
    assert clear["mean"] == -5.0
    assert clear["ci95_high"] < 0
    assert clear["std"] == 0.0
    assert clear["sign_test"]["negative"] == 30
    assert clear["sign_test"]["favours_candidate"] is True
    assert clear["sign_test"]["p_value_two_sided"] < 0.05

    noisy = _paired_bootstrap_ci([-3.0, 4.0] * 15)
    assert noisy["ci95_low"] < 0 < noisy["ci95_high"]
    assert noisy["sign_test"]["favours_candidate"] is False
    assert noisy["mde_80pct_power"] > 0


def test_sign_test_is_exact_and_ignores_ties():
    from ml.train_ppo import _sign_test

    result = _sign_test([-1.0] * 10 + [0.0] * 5)
    assert result["n"] == 10
    assert result["ties"] == 5
    assert result["favours_candidate"] is True
    assert result["p_value_two_sided"] == pytest.approx(2 / 1024)

    balanced = _sign_test([-1.0] * 5 + [1.0] * 5)
    assert balanced["favours_candidate"] is False
    assert balanced["p_value_two_sided"] == 1.0


def _promotion_evaluation(
    *,
    candidate_regret: float,
    reference_regret: float,
    ci_low: float,
    ci_high: float,
    candidate_score: float = 300.0,
    deterministic_score: float = 295.0,
    candidate_delay: float = 95.0,
    reference_delay: float = 95.0,
    candidate_inference: float = 1.0,
    reference_inference: float = 1.0,
    sign_ok: bool = True,
    family_regressions: dict | None = None,
) -> dict:
    return {
        "improvement_demonstrated": ci_high < 0 and sign_ok,
        "paired_comparison": {
            "candidate": {
                "mean_regret_vs_best": candidate_regret,
                "mean_policy_score": candidate_score,
                "mean_policy_total_delay_min": candidate_delay,
                "inference_time_ms_mean": candidate_inference,
            },
            "reference": {
                "mean_regret_vs_best": reference_regret,
                "mean_policy_total_delay_min": reference_delay,
                "inference_time_ms_mean": reference_inference,
            },
            "deterministic_selection": {"mean_score": deterministic_score},
            "per_scenario_delta_vs_reference": family_regressions or {},
            "regret_difference_vs_reference": {
                "mean": candidate_regret - reference_regret,
                "ci95_low": ci_low,
                "ci95_high": ci_high,
                "n": 89,
                "sign_test": {
                    "n": 80,
                    "positive": 20,
                    "negative": 60,
                    "ties": 9,
                    "p_value_two_sided": 0.00001,
                    "favours_candidate": sign_ok,
                },
                "sign_test_ok": sign_ok,
                "effect_size_dz": -0.05,
                "mde_80pct_power": 11.7,
            },
        },
    }


def test_promotion_requires_credible_interval_not_just_lower_mean():
    from ml.train_ppo import _assess_promotion

    # Mean regret is lower, but the interval includes zero: not credible.
    flat = _promotion_evaluation(
        candidate_regret=16.0,
        reference_regret=17.0,
        ci_low=-8.0,
        ci_high=7.5,
    )
    assessment = _assess_promotion(flat)
    assert assessment["recommended"] is False
    assert any("not statistically credible" in reason for reason in assessment["reasons"])

    # Identical policies are reported as no improvement, not as a zero-width
    # interval that "includes zero".
    identical = _promotion_evaluation(
        candidate_regret=17.0,
        reference_regret=17.0,
        ci_low=0.0,
        ci_high=0.0,
    )
    identical_assessment = _assess_promotion(identical)
    assert identical_assessment["recommended"] is False
    assert any("identical to the reference" in reason for reason in identical_assessment["reasons"])

    # Same means, interval entirely below zero and a sign test that agrees:
    # credible.
    credible = _promotion_evaluation(
        candidate_regret=16.0,
        reference_regret=17.0,
        ci_low=-4.0,
        ci_high=-0.2,
        sign_ok=True,
    )
    credible_assessment = _assess_promotion(credible)
    assert credible_assessment["recommended"] is True
    assert credible_assessment["decision"] == "PROMOTE"

    # Interval excludes zero, but the sign test does not favour the candidate:
    # a few large wins must not outweigh many small losses.
    sign_disagrees = _promotion_evaluation(
        candidate_regret=16.0,
        reference_regret=17.0,
        ci_low=-4.0,
        ci_high=-0.2,
        sign_ok=False,
    )
    sign_assessment = _assess_promotion(sign_disagrees)
    assert sign_assessment["recommended"] is False
    assert any("sign test" in reason for reason in sign_assessment["reasons"])


def test_paired_scenario_deltas_use_reference_scores_not_baseline_rank():
    from ml.train_ppo import _paired_scenario_deltas

    per_state = [
        {"scenario": "a", "candidate_score": 110.0, "reference_score": 100.0},
        {"scenario": "a", "candidate_score": 90.0, "reference_score": 100.0},
        {"scenario": "b", "candidate_score": 100.0, "reference_score": 100.0},
        {"scenario": "c", "candidate_score": 110.0, "reference_score": 100.0},
    ]
    result = _paired_scenario_deltas(per_state)
    assert result["a"]["mean_score_delta"] == 0.0
    assert result["a"]["candidate_better"] == 1
    assert result["a"]["candidate_worse"] == 1
    assert result["a"]["relative_delta_pct"] == 0.0
    assert result["b"]["candidate_tied"] == 1
    assert result["c"]["mean_score_delta"] == 10.0
    assert result["c"]["relative_delta_pct"] == 10.0


def test_promotion_rejects_family_regression_even_with_credible_mean():
    from ml.train_ppo import _assess_promotion

    evaluation = _promotion_evaluation(
        candidate_regret=16.0,
        reference_regret=17.0,
        ci_low=-4.0,
        ci_high=-0.2,
        family_regressions={
            "cascading_delay": {
                "decisions": 16,
                "mean_score_delta": 20.5,
                "mean_reference_score": 300.0,
                "relative_delta_pct": 6.83,
                "candidate_better": 0,
                "candidate_worse": 16,
                "candidate_tied": 0,
            }
        },
    )
    assessment = _assess_promotion(evaluation)
    assert assessment["recommended"] is False
    assert any("cascading_delay" in reason for reason in assessment["reasons"])


def test_promotion_rejects_candidate_above_deterministic_ceiling():
    from ml.train_ppo import _assess_promotion

    evaluation = _promotion_evaluation(
        candidate_regret=0.0,
        reference_regret=5.0,
        ci_low=-6.0,
        ci_high=-4.0,
        candidate_score=312.0,
        deterministic_score=295.0,
    )
    assessment = _assess_promotion(evaluation)
    assert assessment["recommended"] is False
    assert any("deterministic selection" in reason for reason in assessment["reasons"])


def test_promotion_rejects_material_delay_regression():
    from ml.train_ppo import _assess_promotion

    evaluation = _promotion_evaluation(
        candidate_regret=0.0,
        reference_regret=5.0,
        ci_low=-6.0,
        ci_high=-4.0,
        candidate_delay=109.0,
        reference_delay=95.0,
    )
    assessment = _assess_promotion(evaluation)
    assert assessment["recommended"] is False
    assert any("measured delay rose" in reason for reason in assessment["reasons"])
