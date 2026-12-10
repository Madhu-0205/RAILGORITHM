"""Regression tests for evidence accuracy and governance hardening.

Each test pins a defect that previously allowed the system to present an
unverified claim as measured evidence, dilute a measured rate with missing
values, or expose a governance action without a role/scope check.
"""
from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.db import Base
from app.domain.pipeline import _candidate_score, generate_recommendation
from app.domain.ppo import PPOAgent
from app.domain.state import initialise_state
from app.models import Decision, Recommendation, Simulation
from app.services.decision_service import (
    evaluate_decision_outcome,
    evaluate_offline_model_candidates,
    get_decision_review_analytics,
)


@pytest.fixture()
def isolated_db():
    """A throwaway database so aggregate reports have a known population.

    The application database forbids deleting decisions, which is correct for
    an audit trail but makes global aggregate tests order-dependent. A separate
    deterministic database keeps those tests honest without weakening the
    append-only guarantee.
    """
    engine = create_engine("sqlite:///:memory:", future=True)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    session = session_factory()
    state = initialise_state("single_line_meet")
    simulation = Simulation(
        id=str(uuid.uuid4()),
        scenario_key="single_line_meet",
        name="Isolated evidence test",
        seed=1,
        status="RUNNING",
        sim_time_min=int(state["sim_time_min"]),
        state_version=int(state["version"]),
        state=state,
        label="SYNTHETIC",
        created_by="test",
    )
    session.add(simulation)
    session.commit()
    try:
        yield session, {
            "id": simulation.id,
            "state_version": simulation.state_version,
        }
    finally:
        session.close()
        Base.metadata.drop_all(engine)
        engine.dispose()


def _add_decision(
    db,
    simulation: dict,
    *,
    affected_stations: list[str] | None = None,
    applied: bool = False,
    validation_status: str = "VALIDATED",
    optimality_gap: float | None = None,
    action: str = "APPROVE",
    prediction_error: dict | None = None,
) -> Decision:
    record = Recommendation(
        id=str(uuid.uuid4()),
        simulation_id=simulation["id"],
        state_version=simulation["state_version"],
        status="DECIDED",
        evidence_status="VALIDATED",
        disagreement=False,
        payload={
            "affected_stations": affected_stations or ["NDL"],
            "recommended": {},
        },
        model_version="test-model",
        optimizer_version="test-optimizer",
        created_by="test",
    )
    db.add(record)
    db.flush()
    decision = Decision(
        id=str(uuid.uuid4()),
        recommendation_id=record.id,
        simulation_id=simulation["id"],
        action=action,
        rationale="Regression test decision.",
        decided_by="test",
        decided_role="SECTION_MASTER",
        applied=applied,
        original_recommendation={
            "optimizer": (
                {"optimality_gap_pct": optimality_gap}
                if optimality_gap is not None
                else {}
            )
        },
        validation={"status": validation_status},
        model_version="test-model",
        optimizer_version="test-optimizer",
        prediction_error=prediction_error,
    )
    db.add(decision)
    return decision


# ---------------------------------------------------------------------------
# Explanation evidence
# ---------------------------------------------------------------------------


def test_constraint_evidence_is_exactly_the_executed_validator_checks():
    payload = generate_recommendation(initialise_state("single_line_meet"))
    executed = payload["recommended"]["validation_checks"]
    rows = payload["explanation"]["structured_evidence"]["D_constraints"][
        "hard_constraints_checked"
    ]

    assert [row["id"] for row in rows] == [check["id"] for check in executed]
    assert [row["phase"] for row in rows] == [check["phase"] for check in executed]
    assert all(row["status"] in {"PASSED", "WARNING", "FAILED"} for row in rows)
    # The old implementation invented HC-001..HC-006 as SATISFIED every time.
    assert all(row["status"] != "SATISFIED" for row in rows)
    assert "HC-001" not in {row["id"] for row in rows}


def test_reasoning_constraints_match_executed_checks_and_avoid_verified_claims():
    payload = generate_recommendation(initialise_state("single_line_meet"))
    executed = payload["recommended"]["validation_checks"]
    reasoning = payload["explanation"]["structured_reasoning"][
        "5_railway_constraints_considered"
    ]

    assert [row["constraint_id"] for row in reasoning] == [
        check["id"] for check in executed
    ]
    assert all(row["status"] != "VERIFIED" for row in reasoning)


def test_uncertainty_is_not_quantified_without_a_measurement():
    payload = generate_recommendation(initialise_state("single_line_meet"))
    structured = payload["explanation"]["structured_evidence"]
    uncertainty = structured["J_uncertainty"]

    assert uncertainty["confidence_available"] is False
    assert uncertainty["quantified"] is False
    assert uncertainty["uncertainty_range_min"] is None
    # The old implementation invented +/- 3.5/5.0/8.0 minute bands.
    assert "±" not in json.dumps(payload["comparison_matrix"])
    assert "Uncertainty Margin" not in json.dumps(payload["comparison_matrix"])


def test_comparison_matrix_reports_measurement_basis_not_safety_verdicts():
    payload = generate_recommendation(initialise_state("single_line_meet"))
    matrix = payload["comparison_matrix"]

    assert all("attribute" in row for row in matrix)
    assert all(row["evidence_class"] in {"OBSERVED", "CALCULATED", "PREDICTED"} for row in matrix)
    encoded = json.dumps(matrix)
    assert "VERIFIED (0 Violations)" not in encoded
    assert "INFEASIBLE" not in encoded


def test_situation_uses_network_corridor_and_excludes_completed_trains():
    state = initialise_state("single_line_meet")
    state["trains"][-1]["status"] = "COMPLETED"
    payload = generate_recommendation(state)
    situation = payload["explanation"]["structured_evidence"]["A_situation"]

    stations = state["network"]["stations"]
    expected_corridor = f"{stations[0]['id']}–{stations[-1]['id']}"
    assert situation["corridor_state"] == expected_corridor
    assert situation["active_trains_count"] == sum(
        1 for train in state["trains"] if train["status"] != "COMPLETED"
    )
    assert expected_corridor in situation["content"]


def test_no_action_comparison_does_not_claim_safety_violations():
    payload = generate_recommendation(initialise_state("single_line_meet"))
    row = next(
        item
        for item in payload["comparison_matrix"]
        if item["attribute"] == "Independent Validation"
    )
    assert row["no_action_baseline"] in {
        "VALIDATED",
        "VALIDATED_WITH_ASSUMPTIONS",
        "INVALID",
        "INCOMPLETE_DATA",
        "NO_FEASIBLE_SOLUTION",
        "not available",
    }


# ---------------------------------------------------------------------------
# Candidate scoring
# ---------------------------------------------------------------------------


def test_zero_measured_delay_is_not_treated_as_missing():
    assert _candidate_score(0.0, 5) == 5.0
    assert _candidate_score(None, 5) == 10**9 + 5


def test_alternative_score_breakdown_matches_measured_components():
    payload = generate_recommendation(initialise_state("single_line_meet"))
    for alternative in payload["alternatives"]:
        if alternative["score"] is None:
            assert alternative["score_breakdown"]["total"] is None
            continue
        breakdown = alternative["score_breakdown"]
        assert breakdown["total"] == alternative["score"]
        assert breakdown["weighted_delay"] == alternative["weighted_delay"]
        assert breakdown["total"] == pytest.approx(
            breakdown["weighted_delay"] + breakdown["residual_penalty"]
        )


# ---------------------------------------------------------------------------
# Offline evaluation honesty
# ---------------------------------------------------------------------------


def test_offline_evaluation_refuses_to_benchmark_without_candidate_predictions(
    isolated_db,
):
    db, simulation = isolated_db
    _add_decision(db, simulation, applied=True)
    db.commit()

    report = evaluate_offline_model_candidates(db, "candidate-x", "1.0")

    assert report["status"] == "INSUFFICIENT_DATA"
    assert report["deployment_gate"] == "INSUFFICIENT_DATA"
    assert report["candidate_model_evaluated"] is False
    assert report["evaluation_basis"] == "HUMAN_DECISION_HISTORY_AGGREGATE"
    assert report["optimality_gap_pct"] is None
    assert report["optimality_gap_samples"] == 0


def test_offline_evaluation_computes_safety_violations_from_recorded_validations(
    isolated_db,
):
    db, simulation = isolated_db
    for index in range(10):
        _add_decision(
            db,
            simulation,
            applied=True,
            validation_status="INVALID" if index < 2 else "VALIDATED",
        )
    db.commit()

    report = evaluate_offline_model_candidates(db, "candidate-x", "1.0")

    assert report["safety_violations"] == 2
    assert report["status"] == "UNSAFE_HISTORY"
    assert report["deployment_gate"] == "REJECTED_UNSAFE"


def test_offline_evaluation_ignores_unapplied_invalid_validations(isolated_db):
    db, simulation = isolated_db
    for index in range(10):
        _add_decision(
            db,
            simulation,
            applied=False,
            validation_status="INVALID" if index < 2 else "VALIDATED",
        )
    db.commit()

    report = evaluate_offline_model_candidates(db, "candidate-x", "1.0")

    assert report["safety_violations"] == 0


def test_offline_evaluation_reports_measured_optimality_gap(isolated_db):
    db, simulation = isolated_db
    for _ in range(10):
        _add_decision(db, simulation, applied=True, optimality_gap=10.0)
    db.commit()

    report = evaluate_offline_model_candidates(db, "candidate-x", "1.0")

    assert report["optimality_gap_samples"] == 10
    assert report["optimality_gap_pct"] == 10.0
    assert report["status"] == "OPTIMALITY_GAP_EXCEEDED"
    assert report["deployment_gate"] == "REQUIRES_REFINEMENT"


def test_offline_evaluation_never_approves_an_unevaluated_candidate(isolated_db):
    db, simulation = isolated_db
    for _ in range(10):
        _add_decision(db, simulation, applied=True, optimality_gap=1.0)
    db.commit()

    report = evaluate_offline_model_candidates(db, "candidate-x", "1.0")

    assert report["candidate_model_evaluated"] is False
    assert report["status"] == "HISTORY_AGGREGATE_ONLY"
    assert report["deployment_gate"] == "HOLD_PENDING_CANDIDATE_EVALUATION"
    assert "not evaluated" in report["rationale"].lower()


# ---------------------------------------------------------------------------
# Analytics denominators and outcome attribution
# ---------------------------------------------------------------------------


def test_review_analytics_use_only_measured_delay_and_resolution_samples(
    isolated_db,
):
    db, simulation = isolated_db
    _add_decision(
        db,
        simulation,
        prediction_error={"delay_error_min": 2.0, "resolution_success": True},
    )
    _add_decision(
        db,
        simulation,
        prediction_error={"delay_error_min": None, "resolution_success": None},
    )
    _add_decision(
        db,
        simulation,
        prediction_error={"delay_error_min": 4.0, "resolution_success": False},
    )
    db.commit()

    accuracy = get_decision_review_analytics(db)["outcome_accuracy"]

    assert accuracy["evaluated_count"] == 3
    assert accuracy["delay_error_samples"] == 2
    assert accuracy["mean_absolute_delay_error_min"] == 3.0
    assert accuracy["resolution_samples"] == 2
    assert accuracy["resolution_success_rate_pct"] == 50.0


def test_review_analytics_report_none_when_nothing_was_measured(isolated_db):
    db, simulation = isolated_db
    _add_decision(
        db,
        simulation,
        prediction_error={"delay_error_min": None, "resolution_success": None},
    )
    db.commit()

    accuracy = get_decision_review_analytics(db)["outcome_accuracy"]

    assert accuracy["mean_absolute_delay_error_min"] is None
    assert accuracy["resolution_success_rate_pct"] is None


def test_outcome_evaluation_does_not_invent_resolution_success(db_session, simulation):
    decision = _add_decision(db_session, simulation)
    decision.predicted_outcome = {"total_delay_min": 10}
    db_session.commit()

    result = evaluate_decision_outcome(db_session, decision.id)

    assert result["prediction_error"]["resolution_success"] is None
    assert "horizon" in result["prediction_error"]["horizon_note"].lower()
    assert result["actual_outcome"]["evaluation_basis"] == "LATEST_SIMULATION_STATE"


# ---------------------------------------------------------------------------
# PPO ranking determinism and degenerate warnings
# ---------------------------------------------------------------------------


class _TiedPolicyModel:
    def __call__(self, global_x, candidate_x):
        import torch

        count = candidate_x.shape[0]
        return torch.zeros(count), torch.zeros(())


def _tied_agent(tmp_path) -> PPOAgent:
    agent = PPOAgent(artifact_dir=tmp_path)
    agent.available = True
    agent.model = _TiedPolicyModel()
    agent.model_version = "test-tied-policy"
    return agent


def _candidates(*ids: str) -> list[dict]:
    return [
        {
            "id": candidate_id,
            "action": {"type": "DO_NOTHING"},
            "source": "HEURISTIC",
        }
        for candidate_id in ids
    ]


def test_ppo_ties_follow_candidate_order_deterministically(tmp_path):
    agent = _tied_agent(tmp_path)
    state = initialise_state("single_line_meet")

    result = agent.rank(state, [], _candidates("CAND-B", "CAND-A"))

    assert [row["candidate_id"] for row in result["ranking"]] == ["CAND-B", "CAND-A"]
    assert result["ranking_is_degenerate"] is False


def test_ppo_single_candidate_ranking_is_flagged_degenerate(tmp_path):
    agent = _tied_agent(tmp_path)
    state = initialise_state("single_line_meet")

    result = agent.rank(state, [], _candidates("ONLY"))

    assert result["ranking_is_degenerate"] is True
    assert "single candidate" in result["disclaimer"].lower()


# ---------------------------------------------------------------------------
# Role / scope enforcement
# ---------------------------------------------------------------------------


def test_review_endpoints_reject_station_master(client, station_headers):
    analytics = client.get(
        "/api/v1/recommendations/review/analytics", headers=station_headers
    )
    dataset = client.get(
        "/api/v1/recommendations/review/dataset", headers=station_headers
    )
    assert analytics.status_code == 403
    assert dataset.status_code == 403


def test_offline_evaluation_requires_admin(client, section_headers):
    denied = client.post(
        "/api/v1/recommendations/models/offline-evaluation",
        headers=section_headers,
    )
    assert denied.status_code == 403

    login = client.post(
        "/api/v1/auth/login",
        json={"username": "ADMIN_001", "password": "Admin@123"},
    )
    assert login.status_code == 200
    admin_headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    allowed = client.post(
        "/api/v1/recommendations/models/offline-evaluation",
        headers=admin_headers,
    )
    assert allowed.status_code == 200
    assert allowed.json()["candidate_model_evaluated"] is False


def test_station_master_cannot_evaluate_out_of_scope_decision(
    client, station_headers, simulation, db_session
):
    decision = _add_decision(
        db_session, simulation, affected_stations=["NDL"]
    )
    db_session.commit()

    response = client.post(
        f"/api/v1/recommendations/decisions/{decision.id}/evaluate",
        headers=station_headers,
    )
    assert response.status_code == 403


def test_station_master_can_evaluate_in_scope_decision(
    client, station_headers, simulation, db_session
):
    decision = _add_decision(
        db_session, simulation, affected_stations=["MLG"]
    )
    db_session.commit()

    response = client.post(
        f"/api/v1/recommendations/decisions/{decision.id}/evaluate",
        headers=station_headers,
    )
    assert response.status_code == 200, response.text
    assert response.json()["actual_outcome"]["evaluation_basis"] == "LATEST_SIMULATION_STATE"
