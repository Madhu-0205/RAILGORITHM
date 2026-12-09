# Offline Evaluation Feed-Freshness Fix

**Scope:** synthetic simulation and offline evaluation only. No live railway feed, signalling or control path is involved.

---

## 1. Symptom

Long PPO training runs sometimes finished with an evaluation section that
contained `decisions: 0` and `skipped: 96`, even though the same checkpoint
scored normally when loaded in a fresh process. The result depended on how long
the training run took, which made benchmark numbers non-deterministic.

## 2. Root cause

`generate_recommendation` calls `evaluate_data_quality`, which gates advice on the
freshness of the signalling feed `FEED-SIGNAL-01`. That feed is synthetic, and
its `last_heartbeat_at` is set when the process starts. During a long training
run the synthetic feed aged past the configured thresholds:

- `degraded_threshold_sec = 15`
- `stale_threshold_sec = 30`
- signalling freshness TTL = `15 s`

Once the feed was degraded or stale, the pipeline withheld every recommendation.
Offline evaluation then had no eligible candidates, so `_eligible_payload`
returned `None` for every step. The same wall-clock dependence also truncated
benchmark PPO reports (for example 44 decisions instead of the full rollout).

This was a real defect: an offline, deterministic evaluation must not depend on
the wall-clock age of a feed that the process itself produces.

## 3. Fix

`OperationalFeedManager.refresh_synthetic_feeds()` updates the heartbeat only for
feeds whose mode is `SYNTHETIC_MOCK_FEED`. Authorised external feeds keep their
real freshness gating.

Offline evaluation and the benchmark harness call this method immediately before
generating a recommendation:

- `backend/ml/train_ppo.py::_eligible_payload`
- `backend/ml/benchmark.py::scenario_benchmark`

The production API path is unchanged. A genuinely stale real feed still gates
advice exactly as before.

## 4. Regression protection

`backend/tests/test_ingestion.py` now covers both directions:

1. `test_refresh_synthetic_feeds_restores_freshness_without_touching_live_feeds`
   ages every feed, refreshes synthetic feeds, and asserts that the authorised
   external feed remains `STALE`.
2. `test_offline_evaluation_refreshes_synthetic_feed` ages the synthetic feed and
   asserts that offline evaluation still produces eligible candidates.

`backend/tests/test_ppo.py::test_paired_evaluation_scores_identical_states`
additionally locks the paired comparison protocol.

## 5. Effect on previously published numbers

Every PPO benchmark produced by a long-running process before this fix is
potentially under-measured. In particular:

- `backend/ml/reports/baseline-v1_ppo.json` — preserved as the historical baseline
  reference and intentionally not rewritten.
- `backend/ml/reports/baseline-v2.7_ppo.json` — historical v2.7 baseline; the
  v2.8 audit quoted 44 decisions from it.
- Early `v2_ppo.json` and `v2_candidate_ppo.json` runs.

The corrected Version 2.0 measurements are stored under new labels so the
historical `v2_*` files stay intact.
`backend/ml/reports/v2_feedfix_ppo.json` contains 44 decisions on the 6 held-out
scenarios (a 14-scenario run produces 92 decisions), and the paired same-state
comparison in `backend/ml/artifacts/v2_candidate_feedfix/ppo_metrics.json`
contains 89 states.

The 44-decision count itself was not wrong: it is the normal size of the held-out
benchmark. What was wrong in affected runs was that a long process could produce
**zero** decisions, and the result depended on run duration. Counts alone are
therefore not enough; the paired comparison is the reliable basis for a
promotion decision.

Historical documents keep their original measurements for traceability, with a
correction note pointing here. No historical benchmark file was silently
rewritten except the Version 2.0 reports that this work owns.

## 6. Limitations

- The synthetic feed is refreshed only for offline evaluation. The live API still
  gates on freshness by design.
- Feed heartbeat refresh does not model ingestion failures; those remain covered
  by the ingestion and data-quality tests.
- This fix does not make the synthetic feed a real telemetry source.
