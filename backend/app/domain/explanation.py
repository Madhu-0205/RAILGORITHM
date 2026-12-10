"""Human-readable explanation generation.

Every statement is derived from the actual pipeline evidence. No confidence
percentage is invented: the evidence status is a categorical assessment of
validation completeness and model agreement.
"""
from __future__ import annotations

from .state import format_minutes, projected_delay

# Recommendations are valid for one decision window. Kept as an explicit
# constant so the evidence and the UI cannot disagree about the expiry.
VALIDITY_WINDOW_MIN = 15


def _fmt(value, suffix: str = "") -> str:
    if value is None:
        return "not available"
    return f"{value}{suffix}"


def _metric(value, suffix: str = "") -> str:
    """Format a measured metric without pretending a missing value is zero."""
    if value is None:
        return "not measured"
    return f"{value}{suffix}"


def _corridor_label(state: dict) -> str:
    """Derive the corridor label from the configured network, never hard-code it."""
    stations = (state.get("network") or {}).get("stations") or []
    if stations:
        return f"{stations[0]['id']}–{stations[-1]['id']}"
    return "configured corridor"


def _active_train_count(state: dict) -> int:
    return sum(
        1 for train in state.get("trains", []) if train.get("status") != "COMPLETED"
    )


def _check_status_label(status: str | None) -> str:
    return {
        "PASS": "PASSED",
        "WARN": "WARNING",
        "FAIL": "FAILED",
    }.get(str(status or ""), str(status or "UNKNOWN"))


def _recommended_checks(recommended: dict | None) -> list[dict]:
    return list((recommended or {}).get("validation_checks") or [])


def _conflict_sentence(conflict: dict) -> str:
    return conflict.get("description", "No description available.")


def build_explanation(
    *,
    state: dict,
    conflicts: list[dict],
    recommended: dict | None,
    alternatives: list[dict],
    optimizer: dict,
    ppo: dict,
    evidence_status: str,
    disagreement: bool,
    baseline: dict | None = None,
    comparison: dict | None = None,
    quantitative: dict | None = None,
    data_issues: list[str] | None = None,
) -> dict:
    now = int(state["sim_time_min"])
    active_trains = _active_train_count(state)
    trains = {train["id"]: train for train in state["trains"]}
    actionable = [conflict for conflict in conflicts if conflict["type"] != "DELAY_RISK"]
    primary = actionable[0] if actionable else (conflicts[0] if conflicts else None)
    affected_ids: list[str] = []
    for conflict in conflicts:
        for train_id in conflict["trains"]:
            if train_id not in affected_ids:
                affected_ids.append(train_id)
    affected = [
        {
            "train_id": train_id,
            "name": trains[train_id]["name"] if train_id in trains else train_id,
            "type": trains[train_id]["train_type"] if train_id in trains else "unknown",
            "priority": trains[train_id]["priority"] if train_id in trains else None,
            "current_delay_min": (
                projected_delay(trains[train_id], now) if train_id in trains else None
            ),
        }
        for train_id in affected_ids
    ]

    if data_issues:
        headline = "Analysis stopped: simulation data is incomplete."
    elif recommended:
        headline = f"Recommendation: {recommended['description']}"
    elif evidence_status == "NO_FEASIBLE_SOLUTION":
        headline = "No feasible operational alternative was found for the configured constraints."
    else:
        headline = "No intervention is recommended from the current analysis."

    q1 = (
        f"At {format_minutes(now)} the simulation reports {len(conflicts)} detected "
        f"conflict(s), {len(actionable)} of which require an operational decision. "
        + (
            _conflict_sentence(primary)
            if primary
            else "No active block, platform, junction or closure conflict is projected in the horizon."
        )
    )

    q2 = (
        "Affected trains: "
        + (
            "; ".join(
                f"{item['train_id']} {item['name']} ({item['type']}, priority "
                f"{item['priority']}, current delay {item['current_delay_min']} min)"
                for item in affected
            )
            if affected
            else "none"
        )
        + "."
    )

    if primary:
        evidence = primary.get("evidence", {})
        if primary["type"] == "SINGLE_LINE_CROSSING":
            windows = evidence.get("block_windows", [])
            window_text = ", ".join(
                f"{window['train_id']} {format_minutes(window['entry_min'])}–"
                f"{format_minutes(window['exit_min'])}"
                for window in windows
            )
            q3 = (
                f"This is a single-line crossing conflict on {primary['location']['label']}. "
                f"Only one train may occupy the bidirectional block at a time, but the "
                f"projected occupancy windows are {window_text}. Configured headway is "
                f"{evidence.get('headway_min')} minutes."
            )
        elif primary["type"] == "HEADWAY":
            q3 = (
                f"Two trains are projected on the same block with less than the configured "
                f"headway. {primary.get('description', '')}"
            )
        elif primary["type"] == "PLATFORM_CAPACITY":
            q3 = (
                f"Platform demand exceeds available capacity at "
                f"{primary['location']['label']}. "
                f"{primary.get('description', '')}"
            )
        elif primary["type"] == "BLOCK_CLOSURE":
            closure = evidence.get("closure", {})
            q3 = (
                f"The route requires a block that is closed for '{closure.get('reason', 'maintenance')}' "
                f"from {format_minutes(closure.get('start_min'))} to "
                f"{format_minutes(closure.get('end_min'))}. This topology has no diversion."
            )
        else:
            q3 = primary.get("description", "The projected state violates a configured constraint.")
    else:
        q3 = "No conflict is currently projected, so there is no safety or capacity violation to resolve."

    if recommended:
        outcome = recommended.get("expected_outcome", {})
        hybrid = (comparison or {}).get("hybrid_recommended") or {}
        no_intervention = (comparison or {}).get("no_intervention") or {}
        weighted_delta = None
        if hybrid.get("weighted_delay") is not None and no_intervention.get("weighted_delay") is not None:
            weighted_delta = round(
                hybrid["weighted_delay"] - no_intervention["weighted_delay"], 2
            )
        residual_delta = None
        if hybrid and no_intervention:
            residual_delta = len(hybrid.get("residual_conflicts", [])) - len(
                no_intervention.get("residual_conflicts", [])
            )
        if recommended.get("action", {}).get("type") == "DO_NOTHING":
            q4 = (
                "No generated candidate strictly improved the measured weighted delay plus "
                "residual-conflict score, so the system recommends continuing without "
                "intervention. The predicted conflict is resolved by the simulation's "
                "priority and block-exclusivity rules, but the operational outcome is not "
                "better than the no-intervention baseline in the measured horizon. "
                "Alternatives remain available for human review."
            )
        else:
            q4 = (
                f"The suggested action is: {recommended['description']} It was selected because, "
                f"among independently validated candidates measured in a cloned "
                f"{outcome.get('simulation_minutes', 75)}-minute simulation, it produced the lowest "
                f"weighted delay plus residual-conflict penalty. "
                + (
                    f"Compared with no intervention, weighted delay changes by "
                    f"{weighted_delta:+.2f} and residual conflicts by {residual_delta:+d}. "
                    if weighted_delta is not None and residual_delta is not None
                    else ""
                )
                + f"Predicted weighted delay is {_fmt(recommended.get('weighted_delay'), ' weighted minutes')}."
            )
    elif evidence_status == "NO_FEASIBLE_SOLUTION":
        q4 = (
            "No candidate could be presented as executable. The optimizer reported "
            f"'{optimizer.get('status')}' and every generated action either failed hard "
            "constraint validation or left a critical conflict unresolved. The system does "
            "not fabricate a feasible recommendation."
        )
    else:
        q4 = "No recommendation is available from the current evidence."

    checks = (recommended or {}).get("validation_summary", {})
    recommended_checks = _recommended_checks(recommended)
    executed_check_text = ", ".join(
        sorted(
            {
                str(check.get("description") or check.get("id"))
                for check in recommended_checks
            }
        )
    )
    q5 = (
        f"The independent validator ({checks.get('validator_version', 'validator')}) executed "
        f"{checks.get('checks_total', 0)} check(s): {checks.get('checks_passed', 0)} passed, "
        f"{checks.get('checks_warned', 0)} warned, {checks.get('checks_failed', 0)} failed. "
        + (
            f"Executed checks: {executed_check_text}. "
            if executed_check_text
            else "No executable check was recorded for this action. "
        )
        + "Constraint feasibility is evaluated against synthetic assumptions, not verified "
        "signalling regulations."
    )

    alt_lines = []
    for item in alternatives:
        outcome = item.get("expected_outcome", {})
        alt_lines.append(
            f"{item['label']} — {'eligible' if item['eligible'] else 'rejected'}; "
            f"predicted total delay {_fmt(outcome.get('total_delay_min'), ' min')}, "
            f"conflict change {outcome.get('conflict_reduction', 'n/a')}"
            + (f"; reason: {item['rejection_reason']}" if item.get("rejection_reason") else "")
        )
    q6 = (
        f"{len(alternatives)} alternative(s) were evaluated in cloned simulations. "
        + (" | ".join(alt_lines) if alt_lines else "No alternatives were generated.")
    )

    rejected = [item for item in alternatives if not item["eligible"]]
    worse = [
        item
        for item in alternatives
        if item["eligible"] and recommended and item["candidate_id"] != recommended["candidate_id"]
    ]
    q7 = (
        "Rejected alternatives: "
        + (
            "; ".join(
                f"{item['label']} ({item.get('rejection_reason') or 'validation failed'})"
                for item in rejected
            )
            if rejected
            else "none were invalid."
        )
        + " Eligible alternatives not selected: "
        + (
            "; ".join(
                f"{item['label']} (weighted delay {item.get('weighted_delay')})"
                for item in worse
            )
            if worse
            else "none."
        )
        + " The final choice is based on measured outcomes, not on an unvalidated model score."
    )

    if recommended:
        outcome = recommended.get("expected_outcome", {})
        hybrid = (comparison or {}).get("hybrid_recommended") or {}
        no_intervention = (comparison or {}).get("no_intervention") or {}
        if hybrid and no_intervention:
            delay_delta = (hybrid.get("weighted_delay") or 0) - (
                no_intervention.get("weighted_delay") or 0
            )
            conflict_delta = len(hybrid.get("residual_conflicts", [])) - len(
                no_intervention.get("residual_conflicts", [])
            )
            benefit_text = (
                f"Relative to no intervention, weighted delay changes by {delay_delta:+.2f} "
                f"and residual actionable conflicts change by {conflict_delta:+d}. "
            )
        else:
            benefit_text = ""
        q8 = (
            f"Expected outcome: total simulated delay {_fmt(outcome.get('total_delay_min'), ' min')}, "
            f"average delay {_fmt(outcome.get('average_delay_min'), ' min')}, "
            f"on-time performance {_fmt(outcome.get('on_time_performance_pct'), '%')}, "
            f"throughput {_fmt(outcome.get('throughput_trains_per_hour'), ' trains/hour')}. "
            + benefit_text
            + f"Residual actionable conflicts after the horizon: "
            f"{len(outcome.get('residual_conflicts', []))}. These are estimates from a cloned "
            "simulation, not measured real-world benefits."
        )
    else:
        q8 = "No expected benefit can be claimed without a validated feasible action."

    model_line = (
        f"PPO is {'available' if ppo.get('available') else 'unavailable'}: {ppo.get('reason')}. "
        + (
            "PPO is genuinely trained and evaluated; its metadata is shown in the model registry. "
            if ppo.get("trained")
            else "The recommendation uses a clearly labelled deterministic baseline fallback. "
        )
    )
    q9 = (
        "Residual risks and uncertainty: all traffic data are synthetic; candidate outcomes are "
        "cloned-simulation estimates over the stated evaluation horizon; unmodelled perturbations, "
        "rolling-stock failures and real interlocking rules are out of scope. "
        + model_line
        + (
            " PPO and CP-SAT rankings disagree; both are presented and the disagreement is not "
            "silently resolved."
            if disagreement
            else ""
        )
        + " Constraint feasibility does not certify real-world safety."
    )

    if baseline:
        q10 = (
            f"If the controller rejects the recommendation, the measured no-intervention "
            f"projection gives total delay {_fmt(baseline.get('total_delay_min'), ' min')} with "
            f"{len(baseline.get('residual_conflicts', []))} residual conflict(s). The simulation "
            "will not apply the rejected recommendation. The controller can request alternatives, "
            "defer, modify, or record a rejection with a rationale."
        )
    else:
        q10 = (
            "If the controller rejects or defers, no recommendation is applied to the simulation. "
            "The decision and rationale are recorded, and the controller can request new alternatives."
        )

    if evidence_status == "NO_FEASIBLE_SOLUTION":
        q10 = (
            "Rejecting or deferring is the only safe path while no feasible alternative exists. "
            "The closure or capacity condition must change before a feasible recommendation can "
            "be generated; the system will not invent one."
        )

    key_facts = [
        f"Evidence status: {evidence_status}",
        f"Simulation time: {format_minutes(now)}",
        f"Actionable conflicts detected: {len(actionable)}",
        f"CP-SAT solver status: {optimizer.get('status')}",
        f"PPO: {'trained policy available' if ppo.get('trained') else 'unavailable — baseline fallback'}",
        f"Model disagreement: {'yes' if disagreement else 'no'}",
    ]

    constraint_evidence = [
        {
            "constraint_id": check.get("id"),
            "name": check.get("description"),
            "status": _check_status_label(check.get("status")),
        }
        for check in recommended_checks
    ]

    structured_reasoning = {
        "1_operational_situation": q1,
        "2_primary_problem": q3,
        "3_recommended_action": recommended.get("description", "Continue without intervention.") if recommended else "No action recommended.",
        "4_operational_reasoning": q4,
        # Only checks the independent validator actually executed are reported.
        # An empty list is honest: it means no executable action was validated.
        "5_railway_constraints_considered": constraint_evidence,
        "6_alternative_options_evaluated": [
            {
                "label": alt.get("label"),
                "status": "ELIGIBLE" if alt.get("eligible") else "REJECTED",
                "reason_not_chosen": alt.get("rejection_reason") or (
                    f"Higher weighted delay ({alt.get('weighted_delay')} vs {recommended.get('weighted_delay')})"
                    if recommended and alt.get("weighted_delay") is not None and alt.get("candidate_id") != recommended.get("candidate_id")
                    else "Baseline comparison option"
                ),
            }
            for alt in alternatives[:4]
        ],
        "7_expected_consequences": q8,
        "8_consequences_of_no_action": q10,
        "9_verified_evidence": [
            f"State version: {state.get('version')}",
            f"Active trains: {active_trains}",
            f"CP-SAT status: {optimizer.get('status')}",
            f"Validator checks passed: {checks.get('checks_passed', 0)}/{checks.get('checks_total', 0)}",
        ],
        "10_residual_uncertainty": q9,
    }

    # v2.9 Structured Recommendation Evidence Model (Sections A through K).
    # Every value is derived from this run's state, conflicts, measured
    # outcomes and executed validator checks. Nothing is hard-coded as
    # "SATISFIED", "VERIFIED" or an invented ± uncertainty band.
    best_alt = next((alt for alt in alternatives if alt.get("eligible") and (not recommended or alt.get("candidate_id") != recommended.get("candidate_id"))), None)
    no_act_alt = next((alt for alt in alternatives if alt.get("action", {}).get("type") == "DO_NOTHING"), None)
    rec_outcome = (recommended or {}).get("expected_outcome", {})
    alt_outcome = (best_alt or {}).get("expected_outcome", {})
    base_outcome = (baseline or (no_act_alt or {}).get("expected_outcome", {}))
    action = (recommended or {}).get("action") or {}

    corridor = _corridor_label(state)
    occupied_blocks = sum(
        1
        for value in state.get("block_occupancy", {}).values()
        if value.get("train_id")
    )
    horizon = (
        rec_outcome.get("simulation_minutes")
        or optimizer.get("horizon_min")
        or "stated"
    )
    recommended_validation_status = (
        (recommended or {}).get("action_validation_status")
        or (recommended or {}).get("validation_status")
    )
    alternative_validation_status = (best_alt or {}).get("action_validation_status")
    no_action_validation_status = (no_act_alt or {}).get("action_validation_status")

    def _value(payload: dict, key: str):
        value = (payload or {}).get(key)
        return value if isinstance(value, (int, float)) else None

    rec_total_delay = _value(rec_outcome, "total_delay_min")
    base_total_delay = _value(base_outcome, "total_delay_min")
    delay_savings = (
        base_total_delay - rec_total_delay
        if rec_total_delay is not None and base_total_delay is not None
        else None
    )
    conflict_reduction = rec_outcome.get("conflict_reduction")

    situation_text = (
        f"At {format_minutes(now)}, the {corridor} corridor has {active_trains} active "
        f"train(s) and {occupied_blocks} occupied block(s). {len(conflicts)} conflict(s) "
        f"were detected, of which {len(actionable)} are actionable regulation events."
    )
    detection_text = (
        f"Forward simulation detected {primary['type'] if primary else 'NO_ACTIONABLE_CONFLICT'}: "
        + (_conflict_sentence(primary) if primary else "Normal scheduled traffic flow.")
    )

    evidence_items = [
        {"id": "E1", "fact": "Active trains (excluding completed)", "value": str(active_trains), "category": "OBSERVED", "source": "SIMULATION_STATE", "evidence_class": "OBSERVED"},
        {"id": "E2", "fact": "Current simulation time", "value": format_minutes(now), "category": "OBSERVED", "source": "SIMULATION_CLOCK", "evidence_class": "OBSERVED"},
        {"id": "E3", "fact": "Actionable conflicts", "value": str(len(actionable)), "category": "CALCULATED", "source": "FORWARD_INTERVAL_CHECK", "evidence_class": "CALCULATED"},
        {"id": "E4", "fact": "CP-SAT solver status", "value": str(optimizer.get("status", "UNKNOWN")), "category": "CALCULATED", "source": "OR_TOOLS_CPSAT", "evidence_class": "CALCULATED"},
        {"id": "E5", "fact": "Independent validator checks passed", "value": f"{checks.get('checks_passed', 0)}/{checks.get('checks_total', 0)}", "category": "CALCULATED", "source": "INDEPENDENT_VALIDATOR", "evidence_class": "CALCULATED"},
    ]
    if recommended:
        evidence_items.append(
            {
                "id": "E6",
                "fact": "Predicted total-delay change versus no intervention",
                "value": "not measured" if delay_savings is None else f"{delay_savings:+d} min",
                "category": "PREDICTED",
                "source": "CLONED_SIMULATION",
                "evidence_class": "PREDICTED",
            }
        )
        evidence_items.append(
            {
                "id": "E7",
                "fact": "Predicted actionable-conflict change",
                "value": (
                    "not measured"
                    if conflict_reduction is None
                    else f"{conflict_reduction:+d}"
                ),
                "category": "PREDICTED",
                "source": "CLONED_SIMULATION",
                "evidence_class": "PREDICTED",
            }
        )

    # Constraint rows come only from the checks the validator actually ran.
    hard_constraints_list = [
        {
            "id": check.get("id"),
            "phase": check.get("phase"),
            "description": check.get("description"),
            "status": _check_status_label(check.get("status")),
            "detail": check.get("detail"),
            "evidence_class": "CALCULATED",
        }
        for check in recommended_checks
    ]
    soft_constraints_list: list[dict] = []

    gained: list[str] = []
    if conflict_reduction is not None:
        gained.append(
            f"Predicted change in actionable conflicts: {conflict_reduction:+d} over the "
            f"{horizon}-minute cloned-simulation horizon."
        )
    if delay_savings is not None:
        if delay_savings > 0:
            gained.append(
                f"Predicted total delay is {delay_savings} min lower than no intervention "
                f"in the cloned {horizon}-minute simulation."
            )
        else:
            gained.append(
                f"No total-delay saving versus no intervention was measured "
                f"({delay_savings:+d} min change)."
            )
    if recommended_checks:
        passed = sum(1 for check in recommended_checks if check.get("status") == "PASS")
        gained.append(
            f"{passed}/{len(recommended_checks)} executed independent validator checks passed."
        )
    if not gained:
        gained.append("No measured benefit can be claimed from the available evidence.")

    sacrificed: list[str] = []
    hold_min = action.get("hold_min")
    if hold_min:
        sacrificed.append(
            f"Imposes {hold_min} min of controlled station detention on "
            f"{action.get('train_id')} at {action.get('station_id')}."
        )
    if action.get("type") == "SCHEDULE":
        holds = action.get("holds") or []
        if holds:
            sacrificed.append(
                f"The CP-SAT schedule contains {len(holds)} hold instruction(s): "
                + "; ".join(
                    f"{hold.get('train_id')} {hold.get('hold_min')} min at {hold.get('station_id')}"
                    for hold in holds
                )
                + "."
            )
    if not sacrificed:
        sacrificed.append(
            "No material operational sacrifice was identified in the cloned-simulation "
            "measurement. This is not a safety certification."
        )

    comparison_matrix = [
        {
            "attribute": "Expected Total Delay",
            "recommended": _metric(rec_outcome.get("total_delay_min"), " min"),
            "best_alternative": _metric(alt_outcome.get("total_delay_min"), " min") if best_alt else "None",
            "no_action_baseline": _metric(base_outcome.get("total_delay_min"), " min"),
            "operational_significance": "Lower is better; cloned-simulation estimate.",
            "evidence_class": "PREDICTED",
        },
        {
            "attribute": "Average Train Delay",
            "recommended": _metric(rec_outcome.get("average_delay_min"), " min"),
            "best_alternative": _metric(alt_outcome.get("average_delay_min"), " min") if best_alt else "None",
            "no_action_baseline": _metric(base_outcome.get("average_delay_min"), " min"),
            "operational_significance": "Lower is better; cloned-simulation estimate.",
            "evidence_class": "PREDICTED",
        },
        {
            "attribute": "Residual Conflicts",
            "recommended": _metric(len(rec_outcome["residual_conflicts"]) if "residual_conflicts" in rec_outcome else None),
            "best_alternative": _metric(len(alt_outcome["residual_conflicts"]) if best_alt else None),
            "no_action_baseline": _metric(len(base_outcome["residual_conflicts"]) if "residual_conflicts" in base_outcome else None),
            "operational_significance": "Actionable conflicts remaining after the horizon.",
            "evidence_class": "PREDICTED",
        },
        {
            "attribute": "On-Time Performance",
            "recommended": _metric(rec_outcome.get("on_time_performance_pct"), "%"),
            "best_alternative": _metric(alt_outcome.get("on_time_performance_pct"), "%") if best_alt else "None",
            "no_action_baseline": _metric(base_outcome.get("on_time_performance_pct"), "%"),
            "operational_significance": "Cloned-simulation estimate, not a timetable forecast.",
            "evidence_class": "PREDICTED",
        },
        {
            "attribute": "Corridor Throughput",
            "recommended": _metric(rec_outcome.get("throughput_trains_per_hour"), " tph"),
            "best_alternative": _metric(alt_outcome.get("throughput_trains_per_hour"), " tph") if best_alt else "None",
            "no_action_baseline": _metric(base_outcome.get("throughput_trains_per_hour"), " tph"),
            "operational_significance": "Cloned-simulation estimate.",
            "evidence_class": "PREDICTED",
        },
        {
            "attribute": "Independent Validation",
            "recommended": _fmt(recommended_validation_status),
            "best_alternative": _fmt(alternative_validation_status) if best_alt else "None",
            "no_action_baseline": _fmt(no_action_validation_status),
            "operational_significance": "Configured-constraint validator only; not a real-world safety certification.",
            "evidence_class": "CALCULATED",
        },
        {
            "attribute": "Measurement Basis",
            "recommended": rec_outcome.get("measurement") or "not available",
            "best_alternative": alt_outcome.get("measurement") if best_alt else "None",
            "no_action_baseline": base_outcome.get("measurement") or "not available",
            "operational_significance": "Deterministic cloned simulation; no probabilistic forecast or confidence percentage.",
            "evidence_class": "OBSERVED",
        },
    ]

    structured_evidence = {
        "A_situation": {
            "title": "A. Operational Situation",
            "content": situation_text,
            "evidence_class": "OBSERVED",
            "operational_posture": (
                "REGULATION_REQUIRED" if actionable else "NORMAL_OPERATION"
            ),
            "active_trains_count": active_trains,
            "corridor_state": corridor,
        },
        "B_detection": {
            "title": "B. Problem / Opportunity Detection",
            "content": detection_text,
            "evidence_class": "CALCULATED",
            "primary_conflict_type": primary.get("type") if primary else None,
            "location_summary": (
                (primary.get("location") or {}).get("label") if primary else "No active conflict"
            ),
            "time_to_conflict_min": (
                max(0, int(primary["start_min"]) - now)
                if primary and primary.get("start_min") is not None
                else None
            ),
        },
        "C_evidence": {
            "title": "C. Observations and Calculations",
            "items": evidence_items,
        },
        "D_constraints": {
            "title": "D. Operational Constraints",
            "validation_status": recommended_validation_status,
            "hard_constraints_checked": hard_constraints_list,
            "soft_constraints_evaluated": soft_constraints_list,
            "note": (
                "Only checks executed by the independent validator are listed. "
                "An empty list means no executable action was validated."
            ),
        },
        "E_recommended_action": {
            "title": "E. Recommended Action",
            "action_type": action.get("type") if recommended else "NONE",
            "label": recommended.get("label", "No action") if recommended else "No intervention",
            "description": recommended.get("description", "Continue current operation.") if recommended else "No action recommended.",
            "target_train_id": action.get("train_id"),
            "location": (
                action.get("station_id")
                or action.get("section_id")
                or ((primary.get("location") or {}).get("label") if primary else None)
            ),
            "parameters": {
                key: value
                for key, value in action.items()
                if key not in {"type", "train_id", "station_id", "section_id"}
            },
            "operational_rationale": (
                recommended.get("description", "") if recommended else "No action recommended."
            ),
            "evidence_class": "CALCULATED",
        },
        "F_expected_outcome": {
            "title": "F. Expected Outcome",
            "content": q8,
            "evidence_class": "PREDICTED",
            "metrics": rec_outcome,
            "conflict_reduction": conflict_reduction,
            "throughput_impact": (
                f"{rec_outcome.get('throughput_trains_per_hour', 'n/a')} tph "
                f"(no intervention {base_outcome.get('throughput_trains_per_hour', 'n/a')} tph)"
                if recommended
                else "not applicable"
            ),
        },
        "G_alternative_actions": {
            "title": "G. Alternative Actions Evaluated",
            "alternatives_count": len(alternatives),
            "feasible_alternatives_count": sum(
                1 for alt in alternatives if alt.get("eligible")
            ),
            "alternatives_summary": [
                {
                    "label": alt.get("label"),
                    "outcome_delay_min": (alt.get("expected_outcome") or {}).get("total_delay_min"),
                    "status": "ELIGIBLE" if alt.get("eligible") else "REJECTED",
                }
                for alt in alternatives[:5]
            ],
            "alternatives_list": [
                {
                    "label": alt.get("label"),
                    "eligible": alt.get("eligible"),
                    "rejection_reason": alt.get("rejection_reason"),
                    "weighted_delay": alt.get("weighted_delay"),
                }
                for alt in alternatives[:5]
            ],
        },
        "H_no_action_consequence": {
            "title": "H. No-Action Consequence Forecast",
            "content": q10,
            "evidence_class": "PREDICTED",
            "baseline_metrics": base_outcome,
        },
        "I_trade_offs": {
            "title": "I. Operational Trade-Offs",
            "gained": gained,
            "sacrificed": sacrificed,
        },
        "J_uncertainty": {
            "title": "J. Uncertainty & Limitations",
            "content": q9,
            "confidence_available": False,
            "quantified": False,
            "uncertainty_range_min": None,
            "note": (
                "No quantified uncertainty range or confidence percentage is "
                "produced. Outcomes are deterministic cloned-simulation estimates."
            ),
            "data_quality_caveat": "All data synthetic testbed data; simulation estimates do not guarantee field interlocking.",
        },
        "K_validity": {
            "title": "K. Recommendation Validity & Expiry",
            "state_version": state.get("version"),
            "valid_until_sim_time": format_minutes(now + VALIDITY_WINDOW_MIN),
            "validity_window_min": VALIDITY_WINDOW_MIN,
            "revalidation_triggers": [
                f"Simulation clock advances past {VALIDITY_WINDOW_MIN} min",
                "New emergency caution order (TSR) issued",
                "Unexpected train breakdown or manual signal override",
            ],
        },
    }

    return {
        "headline": headline,
        "evidence_status": evidence_status,
        "structured_evidence": structured_evidence,
        "comparison_matrix": comparison_matrix,
        "evidence_items": evidence_items,
        "questions": {
            "1_what_is_happening": q1,
            "2_which_trains_are_affected": q2,
            "3_why_is_this_a_conflict": q3,
            "4_why_is_this_recommended": q4,
            "5_which_constraints_were_checked": q5,
            "6_which_alternatives_were_evaluated": q6,
            "7_why_were_other_alternatives_rejected": q7,
            "8_what_is_the_expected_benefit": q8,
            "9_what_risks_or_uncertainties_remain": q9,
            "10_what_if_the_controller_rejects": q10,
        },
        "structured_reasoning": structured_reasoning,
        "key_facts": key_facts,
        "confidence_policy": (
            "No arbitrary confidence percentage is displayed. The categorical evidence "
            "status reflects validation completeness and model agreement only."
        ),
        "comparison": comparison or {},
    }
