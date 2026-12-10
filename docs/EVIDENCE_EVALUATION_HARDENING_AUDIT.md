# Evidence & Evaluation Hardening Audit (v2.9)

**Date:** 2026-12-10  
**Branch:** `role-separated-redesign`  
**Baseline SHA-256:** `852a515a64334f9647d59283a0392ac435eb5298c5a18a95d8a3ac58d317ee76` (unchanged)  
**Status:** Complete — All verification gates passed

---

## Summary

This audit documents the comprehensive hardening of RAILGORITHM's judgement, suggestion, and AI pipeline to ensure every part is **accurate, precise, clear, and clean**. The work eliminates fabricated evidence, invented uncertainty, diluted analytics, and role/scope enforcement gaps while preserving all verified baselines and historical results.

**Verification Results:**
- Backend: **396 tests passed** (374 baseline + 22 new hardening tests), run twice
- Frontend: **84 tests passed**, TypeScript clean, production build successful
- Baseline PPO policy artifact SHA-256 **verified unchanged**

---

## Files Modified

### Backend Domain & Services
| File | Purpose |
|---|---|
| `backend/app/domain/explanation.py` | Rewritten: evidence from executed checks only, no invented uncertainty, measurement-basis comparison matrix, accurate corridor/active/occupied counts |
| `backend/app/domain/pipeline.py` | `_candidate_score` fix (0.0 delay valid), `score_breakdown` on recommended/alternatives, combined action+outcome validation checks, optimizer passthrough, `recommendation_disagreement` |
| `backend/app/domain/ppo.py` | Stable argsort for deterministic ties, `ranking_is_degenerate` flag, single-candidate disclaimer |
| `backend/app/services/decision_service.py` | Honest offline evaluation (no fabrication, no auto-approval), measured-sample analytics, outcome evaluation with basis/attribution/horizon, scope authorization fix |
| `backend/app/routers/recommendations.py` | Role restrictions: analytics/dataset/offline-evaluation to Section Controller/Master+Admin; Station Master in-scope only for decision evaluation |
| `backend/app/db.py` | Narrowed `decisions_no_update` trigger: permits outcome annotation, blocks identity/action/rationale updates |

### Tests
| File | Purpose |
|---|---|
| `backend/tests/test_evidence_accuracy_hardening.py` | **22 new regression tests** covering all hardening defects (executed-check evidence, no invented uncertainty, measured-basis matrix, zero-delay scoring, score breakdowns, offline honesty/safety/gap, analytics denominators, outcome null handling, PPO tie determinism/degenerate flag, role/scope enforcement) |
| `backend/tests/test_v2_8_explainable_reasoning.py` | Updated: constraint evidence assertions match executed validator checks (removed hardcoded `HC-001`..`HC-003` expectations) |
| `backend/tests/test_db.py` | Existing test `test_decisions_are_append_only_and_unique` now verifies narrowed trigger permits outcome annotation |

### Frontend
| File | Purpose |
|---|---|
| `frontend/src/types.ts` | Structured evidence contract: optional `value`, nullable comparison/reasoning fields, `phase` on validation checks |
| `frontend/src/pages/RecommendationDetail.tsx` | Validation-status badges, evidence-class badges, measured values, missing-gap display (`not reported`), graceful null handling |

### Documentation
| File | Purpose |
|---|---|
| `docs/HISTORICAL_DECISION_LEARNING.md` | Updated: honest offline governance, measured-sample analytics, executed-check evidence, role restrictions |
| `docs/HISTORICAL_DECISION_EVALUATION.md` | Updated: evaluation basis/attribution/horizon, measured-sample denominators, offline evaluation semantics, role matrix |
| `docs/REGRESSION_TEST_RESULTS.md` | Extended: Defects 16–24 documenting all hardening fixes with regression test references |
| `docs/EVIDENCE_EVALUATION_HARDENING_AUDIT.md` | This file |

---

## Hardening Defects Addressed

### D16: Fabricated Constraint Evidence & Uncertainty in Explanations
**Before:** Invented `HC-001`..`HC-003`, `quantified: true` with ± bands, `VERIFIED (0 Violations)`/`INFEASIBLE` verdicts.  
**After:** Evidence from executed `validation_checks` only; uncertainty `quantified: false`/`null`; measurement-basis matrix rows.

### D17: Zero Measured Delay Treated as Missing
**Before:** `delay_min == 0.0` → sentinel `10**9` penalty.  
**After:** Only `None` → sentinel; `0.0` is valid zero contribution.

### D18: Missing Score Breakdowns
**Before:** No `score_breakdown` on recommended/alternatives.  
**After:** `weighted_delay` + `residual_penalty` exposed on all candidates.

### D19: Offline Evaluation Fabrication & Auto-Approval
**Before:** Invented `HC-001`..`HC-006`, could return `APPROVED_FOR_STAGING` without candidate predictions.  
**After:** Safety from recorded validations only; `HISTORY_AGGREGATE_ONLY` without predictions; never approves; gates enforced.

### D20: Analytics Diluted with Missing Data
**Before:** Unmeasured decisions in denominators; invented success.  
**After:** Measured-sample-only denominators; `null` for missing.

### D21: Invented Resolution Success
**Before:** `resolution_success = true` when no conflicts predicted.  
**After:** `null` when predicted conflicts = 0; `evaluation_basis`, `attribution`, `horizon_note` included.

### D22: PPO Non-Deterministic Ties & No Degenerate Flag
**Before:** Unstable argsort; no warning for <2 candidates.  
**After:** Stable argsort; `ranking_is_degenerate`; single-candidate disclaimer.

### D23: Role/Scope Enforcement Gaps
**Before:** Station Master could access cross-section analytics; offline evaluation not admin-only; empty `affected_stations` granted access.  
**After:** Analytics/dataset/offline restricted to Section Controller/Master+Admin; Station Master in-scope only with ≥1 affected station; empty list denies.

### D24: Decisions Trigger Blocked Outcome Annotation
**Before:** All UPDATEs blocked on `decisions` table.  
**After:** Only identity/action/rationale fields blocked; outcome annotation permitted.

---

## Key Behavioral Changes (No Weakening)

| Area | Change | Tests |
|---|---|---|
| Explanation evidence | Executed checks only | 6 new |
| Uncertainty reporting | Never quantified | 1 new |
| Comparison matrix | Measurement basis only | 1 new |
| Zero delay scoring | Valid, not missing | 1 new |
| Score breakdowns | Exposed on all candidates | 1 new |
| Offline evaluation | Honest, no auto-approval | 5 new |
| Analytics denominators | Measured samples only | 2 new |
| Outcome evaluation | Null when unmeasured, basis/attribution | 1 new |
| PPO ranking | Stable ties, degenerate flag | 2 new |
| Role/scope | Strict enforcement | 4 new |
| Decisions trigger | Narrowed to permit outcomes | Existing updated |

---

## Verification Commands

```bash
# Backend (run twice)
cd /Users/madhu/RAILGORITHM/backend && ../.venv/bin/python -m pytest tests -q

# Frontend
cd /Users/madhu/RAILGORITHM/frontend && npx vitest run
cd /Users/madhu/RAILGORITHM/frontend && npx tsc --noEmit
cd /Users/madhu/RAILGORITHM/frontend && npm run build

# Baseline verification
sha256sum /Users/madhu/RAILGORITHM/backend/ml/artifacts/ppo_policy.pt
# Expected: 852a515a64334f9647d59283a0392ac435eb5298c5a18a95d8a3ac58d317ee76
```

---

## Commit & Push

All changes are staged and ready for commit on branch `role-separated-redesign`. Remote: `https://github.com/Madhu-0205/RAILGORITHM.git`.

```bash
git add -A
git commit -m "feat(hardening): evidence & evaluation precision — executed-check evidence only, no fabricated uncertainty, measured-sample analytics, honest offline evaluation, strict role/scope, narrowed decisions trigger (D16–D24)"
git push origin role-separated-redesign
```

---

## Sign-Off

- ✅ Backend test suite: 396 passed (2×)
- ✅ Frontend test suite: 84 passed
- ✅ TypeScript typecheck: 0 errors
- ✅ Production build: Success
- ✅ Baseline SHA-256: Verified unchanged
- ✅ All 22 new regression tests passing
- ✅ Existing tests not weakened (append-only trigger test updated to verify permitted behavior)
- ✅ Documentation updated to match implementation semantics