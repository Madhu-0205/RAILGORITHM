# RAILGORITHM v2.9 — HISTORICAL DECISION & OUTCOME LEARNING

## 1. Background & Learning Objectives

Human-in-the-loop decision support systems require a continuous learning and evaluation loop. Operating staff develop operational instincts and local domain knowledge (e.g., local gradient difficulties, weather effects on adhesion, crew duty limits) that mathematical simulators may only approximate.

**RAILGORITHM v2.9** implements a complete **Historical Decision Capture, 3-Way Outcome Comparison, and Offline Model Governance Framework** (`backend/app/services/decision_service.py`).

---

## 2. Decision-Time Data Quality Capture

Whenever a Section Controller or Station Master records a decision (`APPROVE`, `MODIFY`, `REJECT`, `DEFER`, or `REQUEST_ALTERNATIVES`), the system captures a permanent, immutable snapshot of the operational data quality:

- `data_quality_at_decision`: Exact telemetry state (`HEALTHY`, `DEGRADED`, `STALE`, etc.) when the controller made the choice.
- `state_version`: The exact simulation state version pinned to the recommendation.
- `original_recommendation`: The full payload, candidate scores, and optimizer schedules.
- `controller_rationale`: Free-text justification (minimum 5 characters) explaining operational reasoning.
- `structured_rationale_tag`: Categorized reason code (e.g. `SCHEDULE_PRIORITY`, `CREW_DUTY_EXCEEDED`, `PLATFORM_MAINTENANCE`, `PASSENGER_CONNECTION`, `STATION_REQUEST`).

---

## 3. The 3-Way Outcome Evaluation Framework

After an action is applied or the simulation advances, the system performs a three-way comparative evaluation (`evaluate_decision_outcome`):

```
┌────────────────────────────────────────────────────────┐
│            3-WAY OUTCOME COMPARISON MODEL              │
├─────────────────────────┬──────────────────────────────┤
│ 1. AI PREDICTED OUTCOME │ Simulated estimate from AI   │
│ 2. HUMAN CHOSEN ACTION  │ Action selected by controller│
│ 3. OBSERVED OUTCOME     │ Ground-truth result in state │
└─────────────────────────┴──────────────────────────────┘
```

### 3.1 Dimensions of Comparison

1. **Action Concordance**:
   - `MATCHED_RECOMMENDATION`: Controller approved AI recommendation as proposed.
   - `HUMAN_OVERRIDE`: Controller modified parameters (e.g., reduced hold from 10 min to 5 min).
   - `HUMAN_REJECTION`: Controller rejected AI proposal in favor of local operational priority.
   - `DEFERRED`: Decision held pending situation stabilization.

2. **Delay Delta ($\Delta d$)**:
   $$\Delta d = d_{\text{observed}} - d_{\text{ai\_predicted}}$$
   - Quantifies whether reality performed better or worse than the AI simulation forecast.

3. **Conflict Resolution Success**:
   - Compares residual actionable conflicts observed after the horizon against the AI prediction ($\text{Conflicts}_{\text{observed}} \le \text{Conflicts}_{\text{predicted}}$).

### 3.2 Evaluation Horizon & Attribution

Each evaluation records its **evaluation basis**:

- **`LATEST_SIMULATION_STATE`**: The simulation was not advanced by the decision; outcome is read from the current state. The `horizon_note` clarifies this.
- **`APPLIED_ACTION_HORIZON`**: The decision was applied and the simulation advanced; outcome reflects the post-action horizon.

The response includes `attribution` indicating whether the decision was applied (`applied`) or only recorded (`recorded_only`). When no actionable conflicts were predicted, `resolution_success` is `null` (not invented as success or failure).

---

## 4. Offline Model Governance & Deployment Gates

To prevent unvetted models from impacting live operational simulations, RAILGORITHM enforces strict offline evaluation governance (`evaluate_offline_model_candidates`):

### 4.1 Governance Criteria

Before any candidate model (PPO weights or heuristic solver) is promoted to active staging, it must run against the historical decision dataset and baseline scenarios:

1. **Zero Safety Violations ($V = 0$)**:
   - Safety violations are derived **only from recorded validation checks** on applied decisions that have `validation_status` of `INVALID` or `INCOMPLETE_DATA`. The system does **not** fabricate `HC-001`..`HC-006` checks.
   - Any violation in the recorded history triggers immediate rejection with status `UNSAFE_HISTORY`.

2. **Policy Alignment Benchmark ($\ge 70.0\%$)**:
   - The candidate model's top-ranked choice must agree with historical human controller decisions on at least $70\%$ of accepted operational situations.
   - Requires per-decision candidate predictions in the history; without them, alignment is `null` and reported as `candidate_model_evaluated: false`.

3. **Optimality Gap Threshold ($\le 5.0\%$)**:
   - Must not increase total weighted delay beyond the verified CP-SAT baseline schedule.
   - The gap is computed from **measured** score differences between historical applied actions and the deterministic score-minimising reference. With 0 measured samples, the gap is `null`.

4. **Minimum History Sample (10)**:
   - At least 10 applied decisions with complete outcome data are required.

### 4.2 Gate Status Outputs

- **`HISTORY_AGGREGATE_ONLY`**: No per-decision candidate predictions exist; the evaluation reports aggregate historical statistics only and **never approves staging**.
- **`INSUFFICIENT_DATA`**: Less than required sample size of recorded human decisions with outcomes.
- **`UNSAFE_HISTORY`**: One or more safety violations detected in recorded validations of applied decisions.
- **`OPTIMALITY_GAP_EXCEEDED`**: Measured mean optimality gap exceeds the 5.0% threshold.
- **`LOW_ALIGNMENT`**: Policy alignment is below 70.0%.
- **`HOLD_PENDING_CANDIDATE_EVALUATION`**: The candidate cannot be assessed without per-decision predictions; explicit `HOLD` status distinct from approval.

> **Critical**: `evaluate_offline_model_candidates` **never returns `APPROVED_FOR_STAGING`** without candidate predictions. It is a governance audit tool, not an auto-promotion gate.

### 4.3 Access Control

- **Admin-only**: The offline evaluation endpoint (`POST /api/v1/recommendations/models/offline-evaluation`) requires `ADMIN` role.
- **Section Controller / Section Master**: Can access review analytics and dataset export.
- **Station Master**: Restricted to in-scope decisions only (must have at least one affected station in their scope); cannot access cross-section analytics or dataset.

---

## 5. Evidence Integrity & Explanation Hardening

All explanation and audit artifacts now follow strict evidentiary standards:

- **Constraint evidence** derives exclusively from **executed validator checks** (`validation_checks`) — both action-phase and outcome-phase. The system never invents `HC-001`..`HC-006` rows.
- **Uncertainty** is reported as `quantified: false` with `uncertainty_range_min: null` — no invented ± bands.
- **Comparison matrix** uses **measurement basis** rows (`Independent Validation`, `Measurement Basis`) and `_metric: "not measured"` for absent data — no `VERIFIED (0 Violations)` or `INFEASIBLE` claims.
- **Corridor** is derived from `state.network.stations`; **active trains** exclude `COMPLETED` status; **occupied blocks** are counted from actual block occupancy.
- **Score breakdowns** on recommended and alternative candidates expose `weighted_delay + residual_penalty` components explicitly.
- **PPO ranking** uses stable argsort for deterministic tie-breaking and flags `ranking_is_degenerate` when fewer than 2 candidates exist.

---

## 6. Analytics Precision

- **Delay error mean** uses only decisions with **measured** `delay_error_min` (denominator = count of measured samples).
- **Resolution success rate** uses only decisions with non-null `resolution_success` (denominator = count of evaluated samples).
- **Missing data** yields `null` in the response — never diluted means or invented success/failure.

---

## 7. Decision Immutability

- The `decisions` table is append-only for identity, action, and rationale fields (enforced by SQLite trigger).
- **Permitted**: Later annotation of `actual_outcome`, `prediction_error`, `three_way_comparison` via `evaluate_decision_outcome`.
- **Blocked**: Updates to `id`, `recommendation_id`, `user_id`, `action_type`, `controller_rationale`, `structured_rationale_tag`, `data_quality_at_decision`, `state_version`, `original_recommendation`, `created_at`.