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
