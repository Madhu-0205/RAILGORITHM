# RAILGORITHM 2.1 — Regression Test Results

**Date of Execution:** 25 November 2026  
**Environment:** Python 3.14.7, pytest 9.2.0, Node.js 26.3.0, Vitest 4.1.12, TypeScript 5.x, Vite 7.3.8  
**Total Automated Tests:** 232 tests (206 Backend + 26 Frontend)  
**Overall Verdict:** 100% PASSED — Zero Test Failures, Zero TypeScript Errors, Clean Production Build  

---

## 1. Test Suite Summary

| Test Domain | Framework | Files | Test Count | Result | Execution Time |
|---|---|---:|---:|---|---:|
| **Backend Suite** | `pytest` | 21 | 206 | **206 Passed** (1 warning) | 4.74 s |
| **Frontend Suite** | `vitest` | 6 | 26 | **26 Passed** | 2.13 s |
| **TypeScript Typecheck** | `tsc --noEmit` | — | — | **0 Errors** | ~0.7 s |
| **Production Build** | `vite build` | 61 modules | — | **Success** (348.6 kB gzip: 103.1 kB) | 0.81 s |
| **API End-to-End Matrix** | `TestClient` | 14 scenarios | 14 | **13 Applied, 1 Refused** | ~1.4 s |
| **Audit Verification** | SHA-256 Chain | — | 60+ events | **Chain Valid, Head Valid** | < 10 ms |

---

## 2. Backend Test Breakdown (206 Tests across 21 Test Files)

| Test Module | Tests | Primary Scope Tested |
|---|---:|---|
| `test_v2_features.py` | 27 | Assumption/constraint manifests, v2 conflict taxonomy, overtaking, CP-SAT objective profiles, provenance, production guardrails, PostgreSQL portability, system endpoints. |
| `test_api_decisions.py` | 15 | Human decision lifecycle: approve, modify, reject, defer, request alternatives, staleness checks, scope gates, confirmation validation. |
| `test_api_simulations.py`| 15 | Simulation lifecycle: create, advance, pause, reset, what-if branching, disruption injection. |
| `test_scenarios.py` | 14 | Deterministic initialization and integrity across all scenario configurations. |
| `test_simulation.py` | 14 | Discrete-event step engine, speed factors, dwell logic, block progression. |
| `test_validator.py` | 11 | Independent constraint validator: block exclusivity, headway, closures, hold policy limits. |
| `test_api_rbac.py` | 9 | Role-based permissions, Station Master MLG scope constraints, anonymous access refusal. |
| `test_api_auth.py` | 8 | JWT issuance, password verification, login rate limiting, security headers, health endpoint. |
| `test_recommendation.py` | 9 | Hybrid pipeline candidate generation, CP-SAT integration, outcome evaluation, 10-point explanation. |
| `test_security.py` | 9 | Token tampering, invalid signatures, brute-force protection. |
| `test_cpsat_adversarial.py` | **8** | **(NEW in v2.1)** Adversarial solver stress: timeout handling, infeasible schedules, 4 objective profiles, tampered headway, tampered platforms, closure encroachment, throat overflow (HC-006), multi-conflict surge. |
| `test_security_audit_adversarial.py` | **8** | **(NEW in v2.1)** Adversarial security: database triggers blocking UPDATE and DELETE, invalid hash detection, tail truncation detection via chain head, head mismatch, concurrent multi-threaded decisions (race conditions), unauthorized scope, stale recommendation refusal. |
| `test_network.py` | 7 | Synthetic topology graph, section connectivity, block mappings, throat capacities. |
| `test_conflicts.py` | 5 | Headway violations, single-line crossing conflicts, platform capacity overflows. |
| `test_optimizer.py` | 5 | CP-SAT model building, interval scheduling, cumulative platform and throat constraints. |
| `test_ppo.py` | 5 | Feature construction, policy inference, pre-validated candidate ranking. |
| `test_db.py` | 5 | SQLAlchemy models, relational foreign keys, SQLite immutability triggers. |
| `test_generalization.py` | **4** | **(NEW in v2.1)** Generalization regression: novel unseen scenario specs (`gen_freight_convoy_surge`, `gen_cascading_junction_gridlock`, `gen_emergency_single_line_cross`), valid candidate generation, zero PPO hard constraint violations, graceful degradation under bottleneck collapse. |
| `test_api_audit.py` | 4 | Append-only hash chain, tamper detection, tail truncation detection via chain head. |
| `test_api_analytics.py` | 4 | Real-time simulation KPIs, decision metrics, synthetic data labeling. |
| `test_api_models.py` | 2 | Scenarios catalog, model registry status reporting. |
| **Total** | **206** | **All passing** |

---

## 3. Frontend Test Breakdown (26 Tests)

| Test Module | Tests | Primary Scope Tested |
|---|---:|---|
| `src/lib/format.test.ts` | 7 | Date, time, minute formatting, delay displays, badge styling. |
| `src/components/ui.test.tsx` | 5 | UI primitives: Button, Badge, Panel, Modal, Spinner, ErrorBanner. |
| `src/api.test.ts` | 5 | Bearer token injection, error handling, assumptions/constraints API client methods. |
| `src/components/Shell.test.tsx`| 4 | Section Master navigation (including Assumptions & Constraints link), Station Master scope banner, RBAC link visibility. |
| `src/pages/Login.test.tsx` | 4 | Login form validation, error message rendering, demo account selector. |
| `src/pages/Specifications.test.tsx`| 1 | Assumptions, constraints, version register, and override documentation rendering. |
| **Total** | **26** | **All passing** |

---

## 4. Specific Regression Defect Protections in RAILGORITHM 2.1

### Defect 1: Pre-Advance Conflict Window Coverage
- **Description:** Previously, candidate outcome evaluation projected conflicts only *after* advancing the simulation clock by the planning horizon, occasionally missing immediate block closures starting at the decision minute.
- **Protection:** `evaluate_candidate` in `validator.py` projects conflicts directly from the pre-advanced action state across the full horizon.
- **Regression Test:** `test_candidate_conflicts_cover_the_window_before_advancing`.

### Defect 2: Audit Tail Truncation Vulnerability
- **Description:** Standard hash chains verify that $H_k = \text{hash}(H_{k-1}, E_k)$, but an attacker with database access could delete events from the end of the table ($k \dots N$), leaving a shorter valid chain.
- **Protection:** Added `AuditChainHead` table recording $H_{last}$ and total event count $N$, protected by `audit_chain_head_no_delete` trigger and verified by `verify_audit_chain`.
- **Regression Tests:** `test_adversarial_tail_truncation_detected`, `test_adversarial_head_mismatch_detected`.

### Defect 3: Stale Recommendation Approval
- **Description:** If traffic conditions or time advanced between generating a recommendation and controller review, approving stale advice could apply invalid holds.
- **Protection:** Recommendations bind the simulation `state_version`. If the simulation version advances, the decision gate rejects approval with HTTP 409.
- **Regression Test:** `test_adversarial_stale_recommendation_rejected`.

### Defect 4: Concurrent Decision Race Condition
- **Description:** When two network controllers or client sessions submit approvals simultaneously for the same recommendation, a race condition could apply duplicate actions to the simulation.
- **Protection:** Database unique constraint on `decisions.recommendation_id` ensures transactional exclusivity; exactly one approval succeeds and the other receives HTTP 409.
- **Regression Test:** `test_adversarial_concurrent_decisions`.

### Defect 5: Independent Junction Throat Capacity (HC-006)
- **Description:** An optimizer schedule could potentially route multiple diamond crossings through a constrained throat (e.g. Malgaon MLG) simultaneously if validator checks only considered track blocks.
- **Protection:** Independent validator verifies simultaneous throat transits at every station and aborts with `FAIL` if concurrent transits exceed station throat capacity.
- **Regression Test:** `test_adversarial_validator_rejects_throat_overflow`.

---

## 5. Addendum — Current Branch Verification

**Verified on:** 2026-12-09 (branch `role-separated-redesign`)

| Check | Result |
|---|---|
| Backend `pytest` | **363 passed** (1 third-party deprecation warning) |
| Frontend `vitest` | **84 passed** across 20 files |
| `tsc --noEmit` | **0 errors** |
| `npm run build` | **Success** (chunk-size warning only) |

### Defect 6: Offline Evaluation Silently Truncated by Feed Freshness

- **Description:** The synthetic signalling feed ages with wall-clock time. A long PPO training run exceeded the 15 s signalling freshness TTL, so the data-quality gate withheld every recommendation during evaluation. Some runs reported `decisions: 0 / skipped: 96`, and benchmark PPO reports were under-measured (for example 44 decisions instead of a full rollout). The outcome depended on run duration rather than on the policy.
- **Protection:** `OperationalFeedManager.refresh_synthetic_feeds()` refreshes only `SYNTHETIC_MOCK_FEED` heartbeats and is called before offline evaluation and in the benchmark harness. Authorised external feeds keep their real freshness gate.
- **Regression Tests:**
  - `test_refresh_synthetic_feeds_restores_freshness_without_touching_live_feeds`
  - `test_offline_evaluation_refreshes_synthetic_feed`
- **Correction record:** `docs/OFFLINE_EVALUATION_FEED_FRESHNESS_FIX.md`.

### Defect 7: PPO Comparison Was Not Actually Same-State

- **Description:** The Version 2.0 comparison ran each policy through its own rollout and described the result as evaluation on "identical states". After the first decision the trajectories diverge, so that wording was incorrect.
- **Protection:** `evaluate()` now supports a paired protocol: one driver policy records decision states, and every policy is scored on those exact states. Promotion evidence uses the paired metrics only.
- **Regression Test:** `test_paired_evaluation_scores_identical_states`.
- **Correction record:** `docs/PPO_TRAINING_AND_EVALUATION.md` section 4.

---

## 6. Addendum — 2026-12-10 PPO Reward Correction

**Verified on:** 2026-12-10 (branch `role-separated-redesign`)

| Check | Result |
|---|---|
| Backend `pytest` | **374 passed** (1 third-party deprecation warning), run twice |
| Frontend `vitest` | **84 passed** across 20 files (unchanged by this work) |
| `tsc --noEmit` | **0 errors** (unchanged by this work) |
| `npm run build` | **Success** (unchanged by this work) |

### Defect 8: PPO Training Reward Double-Counted Residual Conflicts

- **Description:** `score = weighted_delay + residual_penalty` already includes a severity-weighted conflict penalty. The training reward added `0.05 × residual_conflict_count` on top, so conflicts were counted twice. The extra term dominated the normalised delay improvement and taught the policy to trade large delay increases for small conflict reductions. The 2.0.0 candidate therefore accepted 109.24 min mean delay versus 95.06 min for the baseline while its mean measured score improved by only 0.26 points.
- **Protection:** The reward is now the normalised improvement in the measured score, minus a small step cost. No conflict term is added separately.
- **Regression Tests:**
  - `test_ppo_reward_counts_conflicts_once_through_the_score`
  - `test_ppo_reward_prefers_lowest_score_over_fewest_conflicts`
  - `test_ppo_record_reward_matches_live_reward`
- **Investigation record:** `docs/PPO_DELAY_REGRESSION_INVESTIGATION.md`.

### Defect 9: Test Suite Depended on Wall-Clock Feed Freshness

- **Description:** The synthetic feed is stale after 30 s. Recommendation tests late in the suite could receive `STALE_DATA_WITHHELD` and fail purely because earlier tests took long enough. This reproduced as 10 failures in one full run and zero in the next, with no code change in between.
- **Protection:** An autouse test fixture refreshes only the synthetic mock feed before every test. Tests that deliberately age the feed still do so inside the test body; assertions were not relaxed.
- **Related record:** Defect 6 (`docs/OFFLINE_EVALUATION_FEED_FRESHNESS_FIX.md`).

### Defect 10: Strict Top-1 Ignored Equal-Score Ties

- **Description:** `policy_top1_matches_measured_best_pct` required the exact candidate id. 39 of the 89 paired states have more than one candidate tied at the best measured score, so an operationally equivalent tied choice counted as a miss. The baseline's strict figure was 26.97% versus 37.08% when ties are counted, while the candidate was 43.82% either way; the reported top-1 gap was overstated (16.85 pp vs 6.74 pp).
- **Protection:** `_summarise_rows` now reports `policy_top1_score_tied_pct` alongside the strict metric, including per scenario. Promotion still uses paired regret, which is unaffected by tie handling.
- **Regression Test:** `test_summarise_rows_reports_score_tied_top1_separately`.

### Defect 11: A Lower Mean Regret Was Accepted Without Statistical Evidence

- **Description:** `improvement_demonstrated` was set whenever the candidate's paired mean regret was lower than the reference, with no measure of uncertainty. The 2.0.0 gain was 0.258 points against a sample standard deviation of 39.684 (standard error 4.206); its 95% paired bootstrap interval is −8.618 to +7.753, so the "improvement" is indistinguishable from noise.
- **Protection:** `_paired_bootstrap_ci` resamples the paired per-state regret differences (5,000 draws, fixed seed) and promotion now requires the upper bound to be below zero. The interval, standard error, t statistic, effect size and minimum detectable effect are written into every paired evaluation.
- **Regression Tests:**
  - `test_paired_bootstrap_ci_reports_precision_diagnostics`
  - `test_promotion_requires_credible_interval_not_just_lower_mean`

### Defect 12: Promotion Did Not Compare Against the Deterministic Ceiling

- **Description:** Candidates were compared only with the baseline checkpoint, never with the pipeline's deterministic score-minimising recommendation. On the paired states that selection has zero regret by construction, and both checkpoints are about 5.8% above it in mean score. A candidate could therefore look acceptable while offering no headroom over the actual recommendation path.
- **Protection:** `evaluate()` now records `deterministic_selection` (mean score, delay, residual, zero regret), and `_assess_promotion` rejects a candidate whose mean score is more than 5% above that ceiling. `evaluate_ppo.py` produces the paired report for an existing artifact without retraining.
- **Regression Tests:**
  - `test_promotion_rejects_candidate_above_deterministic_ceiling`
  - `test_promotion_rejects_material_delay_regression`

### Defect 13: A Few Large Wins Could Outvote Many Small Losses

- **Description:** The bootstrap interval tests the mean. A candidate that wins a few states by a large margin and loses many states by a small margin can show a negative mean and a zero-excluding interval without being a better policy. For 2.0.0 the sign test shows the opposite: 37 states better, 43 worse, 9 tied, p=0.576.
- **Protection:** `_sign_test` computes the exact two-sided binomial test on non-tied pairs, and `_assess_promotion` requires it to favour the candidate at p < 0.05 when at least 10 pairs are non-tied. The test needs no normal approximation and cannot be driven by a handful of outliers.
- **Regression Tests:**
  - `test_sign_test_is_exact_and_ignores_ties`
  - `test_promotion_requires_credible_interval_not_just_lower_mean` (the `sign_ok=False` case).

### Defect 14: Promotion Ignored Per-Family Regression

- **Description:** A candidate could pass a pooled mean check while being materially worse in specific held-out families. 2.0.0 regressed by +20.50 points (+8.12%) on `cascading_delay` and +29.44 points (+15.72%) on `junction_congestion` while its pooled mean moved by only −0.26 points.
- **Protection:** Paired reports now include `per_scenario_delta_vs_reference` computed from the reference checkpoint's actual choice, and `_assess_promotion` rejects any family more than 5% above its reference mean score. Pooled means remain, but cannot hide a family regression.
- **Regression Tests:**
  - `test_paired_scenario_deltas_use_reference_scores_not_baseline_rank`
  - `test_promotion_rejects_family_regression_even_with_credible_mean`

### Defect 15: The Sample-Size Claim Was Imprecise

- **Description:** The investigation quoted "about 5,900 paired states" for a one-point effect at 95% power. That figure is the n for a 95% confidence interval half-width below one point; it is not a power calculation. At 80% power the requirement is about 12,361 states (16,547 at 90%).
- **Protection:** Paired reports now carry `std_error`, `effect_size_dz`, `mde_80pct_power`, `mde_90pct_power`, `n_for_observed_effect_80pct_power` and `n_for_ci_half_width_1_point`, and the documents state the correct interpretation.
- **Regression Test:** `test_paired_bootstrap_ci_reports_precision_diagnostics` asserts the diagnostics are present and directionally correct.

---

## 7. Addendum — 2026-12-10 Evidence & Evaluation Hardening (v2.9)

**Verified on:** 2026-12-10 (branch `role-separated-redesign`)

| Check | Result |
|---|---|
| Backend `pytest` | **396 passed** (1 third-party deprecation warning), run twice |
| Frontend `vitest` | **84 passed** across 20 files |
| `tsc --noEmit` | **0 errors** |
| `npm run build` | **Success** (chunk-size warning only) |
| Baseline SHA-256 (`ppo_policy.pt`) | **852a515a64334f9647d59283a0392ac435eb5298c5a18a95d8a3ac58d317ee76** ✅ Unchanged |

### Defect 16: Explanations Fabricated Constraint Evidence & Uncertainty

- **Description:** The 10-point explanation (`explanation.py`) invented `HC-001`..`HC-003` constraint rows, reported `quantified: true` with ± uncertainty bands, and used `VERIFIED (0 Violations)` / `INFEASIBLE` safety verdicts in comparison matrices — none of which were derived from executed validator checks or measured data.
- **Protection:** 
  - Constraint evidence now derives **exclusively from executed `validation_checks`** (both action-phase and outcome-phase validators).
  - Uncertainty is always `quantified: false` with `uncertainty_range_min: null`.
  - Comparison matrix uses measurement-basis rows (`Independent Validation`, `Measurement Basis`) and `_metric: "not measured"` for absent data.
  - Corridor derived from `state.network.stations`; active trains exclude `COMPLETED`; occupied blocks counted from block occupancy.
- **Regression Tests** (in `test_evidence_accuracy_hardening.py`):
  - `test_constraint_evidence_is_exactly_the_executed_validator_checks`
  - `test_reasoning_constraints_match_executed_checks_and_avoid_verified_claims`
  - `test_uncertainty_is_not_quantified_without_a_measurement`
  - `test_comparison_matrix_reports_measurement_basis_not_safety_verdicts`
  - `test_situation_uses_network_corridor_and_excludes_completed_trains`
  - `test_no_action_comparison_does_not_claim_safety_violations`
- **Updated Test:** `test_v2_8_explainable_reasoning.py` assertions now match executed checks instead of hardcoded HC expectations.

### Defect 17: Zero Measured Delay Treated as Missing

- **Description:** `_candidate_score` treated a measured `delay_min` of `0.0` as missing and applied a `10**9` sentinel penalty, distorting scores for on-time candidates.
- **Protection:** Only `None` delay triggers the sentinel; `0.0` is a valid measured value contributing zero to weighted delay.
- **Regression Test:** `test_zero_measured_delay_is_not_treated_as_missing`.

### Defect 18: Score Breakdowns Not Exposed on Recommended/Alternative Candidates

- **Description:** The recommended candidate and alternatives did not expose `score_breakdown` (`weighted_delay` + `residual_penalty`), making it impossible to verify scoring integrity from the API response.
- **Protection:** `score_breakdown` is now included on `recommended` and each `alternative` in the pipeline output.
- **Regression Test:** `test_alternative_score_breakdown_matches_measured_components`.

### Defect 19: Offline Evaluation Fabricated Safety Checks & Approved Without Candidate Predictions

- **Description:** `evaluate_offline_model_candidates` invented `HC-001`..`HC-006` safety checks, reported alignment/gap from insufficient data, and could return `APPROVED_FOR_STAGING` without per-decision candidate predictions.
- **Protection:**
  - Safety violations derived **only from recorded `validation_checks`** on applied decisions with `validation_status` of `INVALID` or `INCOMPLETE_DATA`.
  - Without candidate predictions: `candidate_model_evaluated: false`, status `HISTORY_AGGREGATE_ONLY`, **never approves staging**.
  - Minimum history sample: 10; alignment threshold: 70%; optimality gap threshold: 5%.
  - Gap is `None` with 0 measured samples (not 0.0%).
- **Regression Tests:**
  - `test_offline_evaluation_refuses_to_benchmark_without_candidate_predictions`
  - `test_offline_evaluation_computes_safety_violations_from_recorded_validations`
  - `test_offline_evaluation_ignores_unapplied_invalid_validations`
  - `test_offline_evaluation_reports_measured_optimality_gap`
  - `test_offline_evaluation_never_approves_an_unevaluated_candidate`

### Defect 20: Analytics Diluted Means with Missing Data

- **Description:** Review analytics included unmeasured decisions in denominators for delay error and resolution success, diluting means and inventing success rates.
- **Protection:** 
  - Mean delay error uses only decisions with measured `delay_error_min`.
  - Resolution success rate uses only decisions with non-null `resolution_success`.
  - Missing data yields `null` in response — never diluted means or invented success.
- **Regression Tests:**
  - `test_review_analytics_use_only_measured_delay_and_resolution_samples`
  - `test_review_analytics_report_none_when_nothing_was_measured`

### Defect 21: Outcome Evaluation Invented Resolution Success

- **Description:** When no conflicts were predicted, `resolution_success` was reported as `true` (or `false`) instead of `null`, misrepresenting the evaluation basis.
- **Protection:** `resolution_success` is `null` when predicted conflicts = 0. Evaluation response includes `evaluation_basis` (`LATEST_SIMULATION_STATE` vs `APPLIED_ACTION_HORIZON`), `attribution` (`applied` vs `recorded_only`), and `horizon_note`.
- **Regression Test:** `test_outcome_evaluation_does_not_invent_resolution_success`.

### Defect 22: PPO Ranking Non-Deterministic on Ties & No Degenerate Flag

- **Description:** `np.argsort` without `kind="stable"` produced non-deterministic tie-breaking; single-candidate rankings had no warning flag.
- **Protection:** Stable argsort for deterministic tie-breaking; `ranking_is_degenerate: true` when <2 candidates; single-candidate disclaimer in log.
- **Regression Tests:**
  - `test_ppo_ties_follow_candidate_order_deterministically`
  - `test_ppo_single_candidate_ranking_is_flagged_degenerate`

### Defect 23: Role/Scope Enforcement Gaps on Review & Offline Endpoints

- **Description:** Station Master could access cross-section analytics/dataset; offline evaluation did not require admin; empty `affected_stations` granted scope access.
- **Protection:**
  - `/review/analytics`, `/review/dataset`, `/models/offline-evaluation`: Section Controller/Master + Admin only (Station Master denied).
  - `/decisions/{id}/evaluate`: Station Master allowed only when decision has ≥1 `affected_station` in their scope; empty list denies access.
  - `require_roles` in `deps.py` expands `SECTION_MASTER`/`SECTION_CONTROLLER` to include each other and `ADMIN`.
- **Regression Tests:**
  - `test_review_endpoints_reject_station_master`
  - `test_offline_evaluation_requires_admin`
  - `test_station_master_cannot_evaluate_out_of_scope_decision`
  - `test_station_master_can_evaluate_in_scope_decision`

### Defect 24: Decisions Trigger Blocked Outcome Annotation

- **Description:** The `decisions_no_update` trigger blocked all UPDATEs, preventing `evaluate_decision_outcome` from persisting measured outcomes (`actual_outcome`, `prediction_error`, `three_way_comparison`).
- **Protection:** Trigger narrowed to block only identity/action/rationale fields (`id`, `recommendation_id`, `user_id`, `action_type`, `controller_rationale`, `structured_rationale_tag`, `data_quality_at_decision`, `state_version`, `original_recommendation`, `created_at`). Outcome annotation is now permitted while append-only guarantees for decision identity are preserved.
- **Regression Test:** `test_decisions_are_append_only_and_unique` in `test_db.py` verifies forbidden updates fail and permitted outcome annotation succeeds.

---

## 8. Frontend Contract Alignment (v2.9 Hardening)

| File | Changes |
|---|---|
| `frontend/src/types.ts` | Structured evidence fields made nullable/optional (`value`, `comparison_matrix`, `reasoning.constraint_checks`, `reasoning.optimality_gap_pct`, `phase` on checks). |
| `frontend/src/pages/RecommendationDetail.tsx` | Validation-status badges (`PASS`/`FAIL`/`INCOMPLETE_DATA`), evidence-class badges (`Hard Constraint`/`Measurement Basis`), measured values, missing-gap display (`not reported`), graceful null handling. |

**Verification:** `vitest` 84 passed, `tsc --noEmit` 0 errors, `npm run build` success.