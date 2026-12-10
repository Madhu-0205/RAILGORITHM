# Historical Decision Evaluation & Outcome Tracking (v2.8 / v2.9 Hardening)

**Document ID:** SPEC-V28-HDE  
**Status:** Approved — Hardened  
**Version:** 2.9.0  
**Scope:** Human Controller Feedback, Decision Analytics & Offline Model Learning  

---

## 1. Principles of Operational Decision Feedback

Section Controllers make critical decisions during every shift: approving, modifying, or rejecting AI advisory recommendations. In v2.7 and earlier, these decisions were stored in an immutable audit ledger but never analyzed to measure whether the AI's predictions matched real operational outcomes.

RAILGORITHM v2.8 introduces **Decision Outcome Tracking & Review Analytics** (`backend/app/services/decision_service.py`):
1. Captures structured controller feedback categories and operational rationale tags.
2. Snapshots predicted operational outcomes at decision time.
3. Automatically measures actual operational outcomes as the simulation advances.
4. Computes prediction error distributions (delay error and conflict resolution success).
5. Provides aggregate review analytics and dataset export for offline ML evaluation.

**Strict Safety Principle:** RAILGORITHM NEVER performs online continuous learning or real-time neural network updates. Model feedback is strictly offline, validated, and evaluated on benchmark sets before redeployment.

---

## 2. Decision Feedback Taxonomy

When recording a decision (`POST /api/v1/recommendations/{id}/decision`), the controller specifies:

### Feedback Categories
- `ACCEPTED`: Controller approved the recommended action as proposed.
- `MODIFIED`: Controller adjusted action parameters (e.g., modified hold duration or platform).
- `REJECTED`: Controller rejected the recommendation and opted for alternative regulation.
- `NOT_APPLICABLE`: Operational situation changed before the decision could be executed.
- `SUPERSEDED`: Controller requested fresh alternatives due to emerging network changes.

### Structured Rationale Tags
- `SCHEDULE_PRIORITY`: Standard punctuality protection for premier passenger train.
- `CREW_DUTY_EXCEEDED`: Hours of Employment Regulation (HOER) constraint requires train clearance.
- `PLATFORM_MAINTENANCE`: Unscheduled track or platform obstruction at station.
- `PASSENGER_CONNECTION`: Holding train would break vital passenger connection at junction.
- `STATION_REQUEST`: Station Master requested regulation due to local yard congestion.
- `OTHER`: Exceptional operational circumstances documented in free text.

---

## 3. Predicted vs. Actual Outcome Evaluation

For every applied decision, the system records:

$$\text{PredictedOutcome} = \left\{\text{TotalDelay}_{\text{pred}}, \text{AvgDelay}_{\text{pred}}, \text{Conflicts}_{\text{pred}}\right\}$$

When the simulation clock advances (or the decision is evaluated against the current state), `evaluate_decision_outcome` records the actual outcome:

$$\text{ActualOutcome} = \left\{\text{TotalDelay}_{\text{actual}}, \text{AvgDelay}_{\text{actual}}, \text{Conflicts}_{\text{actual}}\right\}$$

### Prediction Error Metrics
- **Delay Error (min):** $\text{Error}_{\text{delay}} = \text{TotalDelay}_{\text{actual}} - \text{TotalDelay}_{\text{pred}}$
- **Conflict Error:** $\text{Error}_{\text{conflicts}} = \text{Conflicts}_{\text{actual}} - \text{Conflicts}_{\text{pred}}$
- **Resolution Success:** $\text{Success} = \mathbb{I}\left(\text{Conflicts}_{\text{actual}} \le \text{Conflicts}_{\text{pred}}\right)$ — **only computed when predicted conflicts > 0**; otherwise `null`.

### Evaluation Basis & Attribution

Each evaluation response now includes:
- **`evaluation_basis`**: Either `LATEST_SIMULATION_STATE` (decision recorded but not applied; outcome read from current state) or `APPLIED_ACTION_HORIZON` (decision applied and simulation advanced by planning horizon).
- **`attribution`**: `applied` if the decision's action was applied to the simulation; `recorded_only` otherwise.
- **`horizon_note`**: Human-readable context for the evaluation basis (e.g., "Evaluated against current simulation state; decision was recorded but not applied — horizon not advanced" or "Outcome measured after applying decision and advancing simulation by the planning horizon").

> When no actionable conflicts were predicted (`Conflicts_pred = 0`), `resolution_success` is **`null`** — never reported as `true` or `false`.

---

## 4. Decision Review Analytics Endpoints

RAILGORITHM exposes specialized review analytics with **measured-sample-only denominators**:

- `GET /api/v1/recommendations/review/analytics`:
  Returns total decisions, acceptance rate %, action type breakdown, modification patterns (average hold adjustment in minutes), and **mean delay prediction error computed only from decisions with measured `delay_error_min`**. Resolution success rate uses only decisions with non-null `resolution_success`. Missing data yields `null` — never diluted means or invented success.

- `GET /api/v1/recommendations/review/dataset`:
  Exports complete structured decision dataset for offline model benchmarking, drift detection, and heuristic recalibration. Includes all recorded fields, validation checks, and outcome evaluations.

### Role-Based Access

| Endpoint | Section Master / Controller | Station Master | Admin |
|---|---|---|---|
| `/review/analytics` | ✅ Full scope | ❌ Denied | ✅ |
| `/review/dataset` | ✅ Full scope | ❌ Denied | ✅ |
| `/decisions/{id}/evaluate` | ✅ Full scope | ✅ In-scope only* | ✅ |
| `/models/offline-evaluation` | ❌ Denied | ❌ Denied | ✅ Only |

*Station Master scope: The decision must have at least one `affected_station` in the user's assigned scope. An empty `affected_stations` list **does not** grant access.

---

## 5. Offline Model Evaluation Endpoint

`POST /api/v1/recommendations/models/offline-evaluation` (Admin only)

Evaluates a candidate model against historical decisions. **Strict governance:**

- Requires `model_id` (string) and optional `scenario_ids` filter.
- **Cannot benchmark a named model without per-decision candidate predictions**. The history stores the human decision and the deterministic recommendation, but not what a specific candidate model would have chosen at each decision point.
- When candidate predictions are absent:
  - Reports aggregate historical statistics only (`candidate_model_evaluated: false`).
  - Returns status `HISTORY_AGGREGATE_ONLY` — **never `APPROVED_FOR_STAGING`**.
- When candidate predictions exist:
  - Computes safety violations from **recorded validation checks** on applied decisions with `validation_status` of `INVALID` or `INCOMPLETE_DATA`.
  - Computes alignment against human choices.
  - Computes optimality gap from **measured** score differences vs. deterministic reference.
  - Applies gates: `MINIMUM_HISTORY_SAMPLE = 10`, `ALIGNMENT_THRESHOLD_PCT = 70.0`, `OPTIMALITY_GAP_THRESHOLD_PCT = 5.0`.
  - Returns `HOLD_PENDING_CANDIDATE_EVALUATION` if candidate cannot be assessed, or `INSUFFICIENT_DATA` / `UNSAFE_HISTORY` / `OPTIMALITY_GAP_EXCEEDED` / `LOW_ALIGNMENT` as appropriate.

---

## 6. Evidence Integrity in Explanations (v2.9 Hardening)

All explanation artifacts now follow strict evidentiary standards:

| Element | Source | Never Fabricated |
|---|---|---|
| Constraint evidence rows | Executed `validation_checks` (action + outcome phases) | `HC-001`..`HC-006` inventories |
| Uncertainty | `quantified: false`, `uncertainty_range_min: null` | ± bands, confidence % |
| Comparison matrix | `Independent Validation`, `Measurement Basis` rows; `_metric: "not measured"` | `VERIFIED (0 Violations)`, `INFEASIBLE` |
| Corridor | `state.network.stations` | — |
| Active trains | Excluding `COMPLETED` status | — |
| Occupied blocks | Block occupancy records | — |
| Score breakdown | `weighted_delay` + `residual_penalty` | — |
| PPO ranking | Stable argsort; `ranking_is_degenerate` flag for <2 candidates | — |

---

## 7. Analytics Precision (v2.9 Hardening)

| Metric | Denominator | Missing Data |
|---|---|---|
| Mean delay error | Count of decisions with measured `delay_error_min` | `null` (not 0) |
| Resolution success rate | Count of decisions with non-null `resolution_success` | `null` (not invented) |
| Optimality gap (offline) | Count of applied decisions with measured scores | `null` with 0 samples |

---

## 8. Decision Immutability Guarantees

- The `decisions` table is append-only for identity, action, and rationale fields (enforced by SQLite trigger `decisions_no_update`).
- **Permitted**: Later annotation of `actual_outcome`, `prediction_error`, `three_way_comparison` via `evaluate_decision_outcome`.
- **Blocked**: Updates to `id`, `recommendation_id`, `user_id`, `action_type`, `controller_rationale`, `structured_rationale_tag`, `data_quality_at_decision`, `state_version`, `original_recommendation`, `created_at`.
- Regression test: `test_decisions_are_append_only_and_unique` in `test_db.py` verifies the trigger blocks forbidden updates while allowing outcome annotation.