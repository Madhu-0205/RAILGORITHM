# PPO Candidate Delay-Regression Investigation

**Branch:** `role-separated-redesign`  
**Date:** 2026-12-10  
**Scope:** Why `ppo-candidate-ranker-2.0.0` accepts materially higher measured
delay than the deployed `ppo-candidate-ranker-1.0.0` checkpoint, and why it
regresses on `cascading_delay` and `junction_congestion`.  
**Status:** Investigation complete. No checkpoint was promoted. The baseline
`backend/ml/artifacts/ppo_policy.pt` was not modified.

---

## 1. Executive summary

The delay regression is **not** random policy noise. It is the predictable
result of two defects:

1. **The training reward double-counted residual conflicts.** The reward used
   the measured `score` (which already contains a severity-weighted residual
   penalty) *and* added `0.05 × residual_conflict_count` on top. Because score
   improvements are normalised by a ~300-point baseline, the extra conflict term
   was roughly an order of magnitude larger than the delay term. The policy
   learned to minimise conflict count, not the measured score.
2. **The training distribution taught a CP-SAT shortcut.** In the training
   scenarios, a CP-SAT schedule was the best measured action 44.5% of the time
   but appeared in only 10.5% of candidate lists. The policy learned "if a
   CP-SAT candidate exists, pick it." On the held-out set CP-SAT is best only
   32.6% of the time, but the candidate picked it 83.1% of the time; 45 of those
   74 picks were false and accounted for essentially all of the candidate's
   regret.

Two further findings matter for how PPO is positioned:

3. **The apparent regret improvement of 2.0.0 was fragile.** Mean measured score
   moved by only −0.26 points (312.20 → 311.94) across 89 paired states: 37
   states improved, **43 states got worse**, 9 tied, and 44.9% of the total gain
   came from five decisions. This is not a robust ranking improvement.
4. **The deployed baseline is itself a no-op ranker in measured terms.** In all
   88 paired states where a `DO_NOTHING` candidate existed, the baseline
   checkpoint's chosen candidate had exactly the same measured score as
   `DO_NOTHING`. The pipeline's primary deterministic recommendation already
   sorts candidates by measured score and selects the minimum; a perfect PPO
   policy could only match that selection on this objective.

Fixing the reward removes the delay regression, but the retrained policy
(`ppo-candidate-ranker-2.1.0`) collapses to `DO_NOTHING` and does not improve
the measured score. Neither candidate is promotable.

---

## 2. Method

All comparisons use the paired same-state protocol already used for promotion:

- Driver: baseline checkpoint `ppo-candidate-ranker-1.0.0`.
- States: 6 held-out scenario families × seeds `5000, 5001, 5002, 5003` = 89
  evaluable decision states.
- Every policy is scored on the exact same recorded candidates; the trajectory
  is driven by the baseline, so state divergence cannot explain the result.
- A diagnostic harness additionally recorded, for every state, the full eligible
  candidate list with action type, source, measured `score`, `weighted_delay`,
  `total_delay_min`, and residual-conflict severity counts.
- Training-distribution analysis replayed the 120 training episodes
  (7 training families, seeds `1000 + iteration*100 + episode`, 400 decisions).
- An independent check used the three `gen_*` scenarios (seeds `7001–7004`,
  24 decisions). Those runs are independent rollouts, not paired states, and are
  reported only as supporting context.

Raw diagnostic output is reproducible with the commands in section 8.

---

## 3. Finding 1 — reward double-counted residual conflicts

### 3.1 What the code did

`backend/ml/train_ppo.py` computed the training reward as:

```text
improvement   = (do_nothing_score - chosen_score) / |do_nothing_score|
conflict_bonus = 0.05 × (do_nothing_residual_count - chosen_residual_count)
reward         = improvement + conflict_bonus - 0.01
```

But `pipeline` defines:

```text
score = weighted_delay + residual_penalty
residual_penalty = Σ severity_penalty(actionable residual conflicts)
severity_penalty = {CRITICAL: 100, HIGH: 5, MEDIUM: 2, LOW: 1}
```

Residual conflicts were therefore counted **twice**: once inside `score`, and
again in `conflict_bonus`.

### 3.2 Why the second term dominated

Mean measured scores are around 300. A 25-point score improvement contributes
`25 / 300 ≈ 0.083` to the reward. A reduction of five residual conflicts
contributes `5 × 0.05 = 0.25`. The conflict term was about three times larger
than a large delay improvement, and far larger than the typical improvement.

Replaying the training reward formula on the 89 paired states gives:

| Policy on those states | score-improvement term | conflict bonus | total reward |
|---|---:|---:|---:|
| Baseline checkpoint | 0.000 | 0.000 | −0.010 |
| Candidate 2.0.0 | 0.000 | +0.255 | **+0.240** |
| Measured-best candidate | +0.070 | +0.111 | +0.171 |

The candidate received a **higher training reward than the measured-best
candidate** while having a worse measured score (311.94 vs 295.01). That is the
defect in one table: the training objective was not the evaluation objective.

### 3.3 What the policy learned

On the 89 paired states:

| Policy | score | weighted delay | total delay | residual conflicts |
|---|---:|---:|---:|---:|
| Baseline 1.0.0 | 312.202 | 265.82 | 95.06 min | 10.08 |
| Candidate 2.0.0 | 311.944 | 290.888 | 109.24 min | 5.03 |
| Measured best | 295.011 | 260.022 | 95.14 min | 7.89 |

The candidate traded **+25.1 weighted-delay points** for **−5.0 residual
conflicts**, which is roughly a one-for-one exchange under the score's severity
penalties. Mean score barely moved. The measured-best candidate improved both
weighted delay and residual conflicts, so the trade-off was not inherent to the
states; the candidate simply chose worse actions.

Action mix on the same states:

| Policy | DO_NOTHING | PRECEDENCE | HOLD | SCHEDULE |
|---|---:|---:|---:|---:|
| Baseline 1.0.0 | 59 | 29 | 0 | 1 |
| Candidate 2.0.0 | 2 | 0 | 13 | **74** |
| Measured best | 27 | 0 | 33 | 29 |

The candidate collapsed onto `SCHEDULE` (the CP-SAT candidate).

---

## 4. Finding 2 — the CP-SAT shortcut

Training-distribution replay (400 decisions, 120 episodes):

| Action | Share of all candidates | Share of measured-best actions |
|---|---:|---:|
| HOLD | 40.8% | 22.8% |
| PRECEDENCE | 35.6% | 1.5% |
| DO_NOTHING | 13.2% | 31.3% |
| SCHEDULE (CP-SAT) | **10.5%** | **44.5%** |

A CP-SAT schedule is rare but usually best when it appears. The policy learned a
source shortcut rather than a contextual judgement: "CP-SAT present → choose it".

On the held-out states:

- CP-SAT was available in 74 of 89 states.
- CP-SAT was the measured-best action in 29 of 89 states (32.6%).
- The candidate picked CP-SAT in 74 of 89 states (83.1%).
- 29 picks were correct; **45 were false**.
- Regret from the 45 false picks: **1400.0 score points**.
- Regret from missed CP-SAT-best states: **0.0** (it never missed one, because it
  almost always picked CP-SAT when present).

Essentially all of the candidate's regret came from over-selecting CP-SAT on
states where a hold or no-op was better. `junction_congestion` and
`cascading_delay` are the families where this is most costly, which matches the
reported per-family regressions.

The candidate's `source_cp_sat` feature is legitimate context, but the training
distribution made it a near-deterministic shortcut. The model is not given any
candidate outcome features, so it cannot tell a low-delay CP-SAT schedule from a
high-delay one. That limitation is discussed in section 7.

---

## 5. Finding 3 — the reported regret gain was not robust

Paired per-state score differences, candidate minus baseline:

- mean: **−0.258** (a 0.08% change on a ~312-point score)
- median: 0.0
- candidate better: 37 states
- candidate worse: **43 states**
- tied: 9 states
- the five largest improvements account for **44.9%** of the total gain

Per-scenario mean score difference (candidate − baseline), with the relative
change against that family's reference mean:

| Scenario | States | Reference mean | Mean delta | Relative delta | Better / worse / tied |
|---|---:|---:|---:|---:|---:|
| `double_line_overtaking` | 16 | 146.688 | −15.94 | −10.87% | 8 / 8 / 0 |
| `junction_congestion` | 16 | 187.250 | **+29.44** | **+15.72%** | 0 / 14 / 2 |
| `maintenance_window` | 16 | 95.688 | −11.75 | −12.28% | 12 / 0 / 4 |
| `cascading_delay` | 16 | 252.500 | **+20.50** | **+8.12%** | 0 / 16 / 0 |
| `disruption_recovery` | 9 | 140.778 | −0.44 | −0.32% | 5 / 1 / 3 |
| `time_varying_demand` | 16 | 975.312 | −23.44 | −2.40% | 12 / 4 / 0 |

The mean improvement is carried by a handful of decisions while two families
regress consistently and materially: `cascading_delay` by 8.12% and
`junction_congestion` by 15.72% of their reference mean score. A mean-only
promotion rule would therefore have approved a policy that is worse in two of
six held-out families. The gate now rejects any family above +5%.

### 5.1 Top-1 is sensitive to equal-score ties

The strict top-1 metric requires the exact candidate id. 39 of 89 paired states
have more than one candidate tied at the best measured score, so choosing an
operationally equivalent tied action is counted as a miss. Counting score ties
as matches changes the baseline from 26.97% to 37.08% while leaving the
candidate at 43.82%, shrinking the reported top-1 gap from 16.85 pp to 6.74 pp.
Regret is unaffected and remains the promotion metric. New evaluation runs now
report both `policy_top1_matches_measured_best_pct` (strict id) and
`policy_top1_score_tied_pct` (tie-aware, the fairer operational comparison).

### 5.2 The regret "improvement" is not statistically credible

A lower mean regret is not by itself evidence of a better policy. The paired
per-state regret difference (candidate minus baseline, so negative is better)
was analysed with 5,000 paired bootstrap resamples and an exact sign test:

| Metric | Value |
|---|---:|
| Paired states | 89 |
| Mean difference | −0.258 points |
| Standard deviation (sample) | 39.684 points |
| Standard error | 4.206 points |
| 95% bootstrap interval | **−8.618 to +7.753** |
| t statistic | −0.061 |
| p (normal approximation, two-sided) | 0.951 |
| Sign test: candidate better / worse / tied | 37 / 43 / 9 |
| Exact sign-test p (two-sided) | 0.576 |
| Effect size (Cohen's d_z) | −0.0065 |
| Minimum detectable effect, 80% power | 11.785 points |
| Minimum detectable effect, 90% power | 13.635 points |

Both tests agree: the interval includes zero and the candidate loses more states
than it wins. The observed effect is 0.65% of one standard deviation, and this
study can only detect effects around 11.8 points at 80% power. The 2.0.0
"improvement" is therefore indistinguishable from noise.

For precision, the sample-size arithmetic previously quoted was wrong. The
`(1.96 × 39.684 / 1)² ≈ 6 050` figure is the n needed for a **95% confidence
interval half-width below one point**, not for 80% power. Detecting a one-point
paired effect at 95% confidence with 80% power requires about **12 361** paired
states (16 547 at 90% power); detecting the observed 0.258-point effect at 80%
power would require about **185 080**. Promotion now requires the interval to
exclude zero and the sign test to agree, not just a lower mean
(`_paired_bootstrap_ci`, `_sign_test`, `_assess_promotion` in
`backend/ml/train_ppo.py`).

### 5.3 The deterministic pipeline is the ceiling for this objective

`generate_recommendation` sorts eligible candidates by measured `score` and
selects the minimum, so on these states it has zero regret by construction:

| Selection | Mean score | Mean total delay | Mean residual | Mean regret |
|---|---:|---:|---:|---:|
| Pipeline deterministic minimum | **295.011** | 95.13 min | 7.89 | 0.0 |
| Baseline PPO 1.0.0 | 312.202 | 95.06 min | 10.08 | 17.191 |
| Candidate 2.0.0 | 311.944 | 109.24 min | 5.03 | 16.933 |

The baseline and 2.1.0 are 5.83% above the deterministic ceiling in mean score;
2.0.0 is 5.74% above. The promotion gate now fails any candidate whose mean
score is more than 5% above that ceiling, which makes the structural limitation
explicit rather than implicit.

---

## 6. Finding 4 — correcting the reward removes the regression but not the weakness

`_reward` and `_reward_from_record` now use only the measured score:

```text
reward = (do_nothing_score - chosen_score) / |do_nothing_score| - 0.01
```

No conflict term is added; conflicts are counted once, through `score`. The
change is protected by three regression tests:

- `test_ppo_reward_counts_conflicts_once_through_the_score`
- `test_ppo_reward_prefers_lowest_score_over_fewest_conflicts`
- `test_ppo_record_reward_matches_live_reward`

A new diagnostic candidate was trained with identical hyperparameters and data
into `backend/ml/artifacts/v2_rewardfix/` (version `ppo-candidate-ranker-2.1.0`).
It was **not** written over the baseline or over the 2.0.0 candidate.

Paired result (89 states):

| Policy | score | regret | total delay | residual |
|---|---:|---:|---:|---:|
| Baseline 1.0.0 | 312.202 | 17.191 | 95.06 min | 10.08 |
| Candidate 2.0.0 | 311.944 | 16.933 | 109.24 min | 5.03 |
| Candidate 2.1.0 (reward fix) | 312.202 | 17.191 | 95.06 min | 10.08 |

Independent-rollout benchmark (44 decisions, `backend/ml/reports/v2_rewardfix_ppo.json`):

| Policy | top-1 | regret | total delay | residual |
|---|---:|---:|---:|---:|
| Baseline 1.0.0 | 25.00% | 17.182 | 93.64 min | 10.32 |
| Candidate 2.0.0 | 65.91% | 16.227 | 121.66 min | 1.34 |
| Candidate 2.1.0 | 31.82% | 17.182 | **93.64 min** | **10.32** |

The delay regression is gone, but the policy now chooses `DO_NOTHING` on 88 of
89 paired decisions. It matches the baseline checkpoint's measured outcome
exactly, so the paired regret difference is `0.000` with a 95% interval of
`0.0 to 0.0`. The automated promotion assessment reports `recommended: false`
for two independent reasons: no credible regret improvement, and a mean score
312.202 versus the deterministic selection's 295.011 (5.83% above the ceiling).

On the three independent `gen_*` scenarios (24 decisions, independent rollouts),
the trajectory is driven by the candidate, so the baseline's regret is measured
on a different trajectory in each run:

| Run (candidate driving) | Candidate mean regret | Baseline mean regret on the same run | Candidate mean residual |
|---|---:|---:|---:|
| 2.0.0 | 24.50 | 45.50 | 1.04 |
| 2.1.0 | 74.88 | 74.88 | 17.83 |

These runs are not paired and are not used as promotion evidence. They show that
2.0.0's conflict-seeking behaviour sometimes helps on unseen families, while
2.1.0's no-op collapse does not beat the baseline it is impersonating. Neither
result is a substitute for the paired comparison.

---

## 7. Finding 5 — PPO currently has no measured headroom over the pipeline

Two structural facts explain why the corrected policy cannot show an
improvement:

1. **The baseline checkpoint is effectively a no-op ranker.** The baseline's
   chosen candidate had exactly the same measured score as `DO_NOTHING` in 88 of
   89 paired states. `PRECEDENCE` also tied `DO_NOTHING` in 266 of 285 candidate
   appearances. The deployed policy is not adding measured value today.
2. **The pipeline's primary recommendation is already the score minimiser.**
   `generate_recommendation` sorts eligible candidates by `score` and selects the
   first one. On the immediate-score objective that the evaluation uses, the
   deterministic selection has zero regret by construction. A PPO ranker can only
   match it, not beat it, unless the objective changes.

The policy is also not given candidate outcome features (`weighted_delay`,
`total_delay_min`, residual severity). Asking a 10+28-feature network with ~400
training transitions to predict those outcomes from symbolic action features,
and then to beat a deterministic argmin, is not a realistic promotion target.
Adding the measured outcome or score as a feature would leak the evaluation
target and would not constitute a genuine ranking improvement.

---

## 8. Reproduction

```bash
# Full backend suite (includes the new reward regression tests)
cd backend && ../.venv/bin/python -m pytest tests -q

# Retrain the reward-corrected diagnostic candidate (new artifact dir only)
cd /Users/madhu/RAILGORITHM
PYTHONPATH=backend .venv/bin/python backend/ml/train_ppo.py \
  --output backend/ml/artifacts/v2_rewardfix \
  --reference-artifact backend/ml/artifacts

# Independent held-out benchmark for that artifact
PYTHONPATH=backend .venv/bin/python backend/ml/benchmark.py \
  --ppo --label v2_rewardfix --seeds 5000 5001 --steps 2 \
  --artifact-dir backend/ml/artifacts/v2_rewardfix

# Reproduce the paired delay/conflict decomposition in this document
PYTHONPATH=backend .venv/bin/python backend/ml/diagnose_ppo_tradeoff.py \
  --candidate-artifact backend/ml/artifacts/v2_candidate_feedfix

# Reproduce the paired CI, deterministic ceiling and promotion gate
PYTHONPATH=backend .venv/bin/python backend/ml/evaluate_ppo.py \
  --artifact backend/ml/artifacts/v2_candidate_feedfix \
  --output backend/ml/reports/v2_candidate_feedfix_paired.json
PYTHONPATH=backend .venv/bin/python backend/ml/evaluate_ppo.py \
  --artifact backend/ml/artifacts/v2_rewardfix \
  --output backend/ml/reports/v2_rewardfix_paired.json
```

`backend/ml/diagnose_ppo_tradeoff.py` is analysis-only: it reads artifacts and
prints a JSON report; it never writes a checkpoint. Its per-state records mirror
`train_ppo._record_rollout` plus `_score_records`, extended with weighted delay
and residual severity.

---

## 9. Conclusion and recommendation

**Root cause:** confirmed. The 2.0.0 delay regression was produced by a reward
that double-counted residual conflicts, amplified by a CP-SAT source shortcut
learned from an imbalanced training distribution.

**Promotion decision:** do not promote 2.0.0 or 2.1.0. The baseline checkpoint
remains `backend/ml/artifacts/ppo_policy.pt`
(SHA-256 `852a515a64334f9647d59283a0392ac435eb5298c5a18a95d8a3ac58d317ee76`).

The machine-checked gate, not a judgement call, produces these decisions:

| Candidate | Regret diff. (95% CI) | Sign test | Delay | Vs. ceiling | Families > +5% | Decision |
|---|---|---|---:|---:|---:|---|
| 2.0.0 | −0.258 (−8.618 to +7.753) | 37 better / 43 worse, p=0.576 | 109.24 min (+14.9%) | +5.74% | 2 | **Reject** |
| 2.1.0 | 0.000 (0.0 to 0.0) | 0 non-tied | 95.06 min | +5.83% | 0 | **Reject** |

2.0.0 fails five independent checks: the interval includes zero, the sign test
does not favour it, delay regresses 14.9%, its mean score is 5.74% above the
deterministic ceiling, and two families exceed +5%. 2.1.0 fails because it is
identical to the reference and still 5.83% above the deterministic ceiling. No
single-number judgement is involved.

The gate lives in `_assess_promotion`, is covered by regression tests, and
returns `baseline_checkpoint_replaced: false` unconditionally; replacing the
checkpoint still requires an explicit engineering act.

**Repository changes made by this investigation:**

- `backend/ml/train_ppo.py`: reward aligned with the measured score; the
  conflict double count is removed. Model version for future training runs is
  `ppo-candidate-ranker-2.1.0`.
- `backend/tests/test_ppo.py`: three reward regression tests.
- `backend/ml/artifacts/v2_rewardfix/`: diagnostic 2.1.0 artifact and metrics.
- `backend/ml/reports/v2_rewardfix_ppo.json`: independent benchmark for 2.1.0.
- `backend/ml/reports/v2_candidate_feedfix_paired.json` and
  `backend/ml/reports/v2_rewardfix_paired.json`: paired evaluation with the
  bootstrap interval and deterministic ceiling for each candidate.
- `backend/ml/evaluate_ppo.py`: read-only paired evaluation of an existing
  artifact (used to produce the two report files above).
- `backend/ml/train_ppo.py`: `_paired_bootstrap_ci`, `_sign_test`,
  `_minimum_detectable_effect`, `_paired_scenario_deltas` and
  `_assess_promotion` (statistical gate, per-family guard and
  deterministic-ceiling check). Paired reports also carry a `per_state` audit
  table and the effect size / minimum detectable effect.
- `docs/PPO_PROMOTION_DECISION.md`: the decision record with exact evidence and
  the falsifiable conditions for revisiting PPO.
- `backend/ml/diagnose_ppo_tradeoff.py`: reproducible paired decomposition tool.
- `_summarise_rows` now reports a tie-aware `policy_top1_score_tied_pct`
  alongside the strict exact-id metric, because 39 of 89 states have
  equal-score ties.
- `backend/tests/conftest.py`: autouse refresh of the synthetic feed so test
  outcomes do not depend on wall-clock suite duration.
- This document, plus corrections in `docs/PPO_TRAINING_AND_EVALUATION.md`,
  `docs/PPO_BASELINE_RECONCILIATION.md`, and
  `docs/REGRESSION_TEST_RESULTS.md`.

---

## 10. Decision and recommendations

### 10.1 Decision (recommended and implemented in the gate)

**Retain PPO only as a clearly labelled, non-primary alternative and remove it
from the promotion path.** The deterministic pipeline remains the
recommendation of record. This is the only option supported by the evidence:

| Option | Evidence | Verdict |
|---|---|---|
| Keep trying to promote PPO on the current objective | Ceiling is the deterministic argmin; baseline has 17.19 regret vs 0.0; 2.0.0 is not credible | Rejected — no achievable headroom |
| Promote 2.0.0 | Delay +14.9%, CI includes zero, two families regress | Rejected |
| Promote 2.1.0 | No change vs baseline, 5.83% above ceiling | Rejected |
| Keep PPO as secondary, labelled research signal | Adds no measured value but preserves PPO/CP-SAT disagreement for humans | **Accepted** |
| Redesign the objective before any future training | Only path to real headroom, but needs data and a new target | Deferred — see 10.3 |

Concretely: `promotion_assessment.recommended` is `false` for every current
candidate, the promotion gate is machine-checked, and the human controller
remains the decision-maker. Any UI surface that shows PPO must label it as a
non-primary alternative and must not present policy probabilities as
confidence.

### 10.2 Precision rules now enforced

1. A lower mean regret is not evidence. The 95% paired bootstrap interval must
   exclude zero (`_paired_bootstrap_ci`).
2. The exact sign test must favour the candidate at p < 0.05 when at least 10
   pairs are non-tied, so a few large wins cannot outvote many small losses.
3. Mean measured delay must not rise more than 5% versus the reference.
4. Mean score must not be more than 5% above the deterministic selection, which
   is the ceiling for this objective.
5. No held-out scenario family may regress more than 5% against its reference
   mean score.
6. Mean inference time must not exceed 3× the reference.
7. Top-1 is reported both strictly and tie-aware; regret remains the promotion
   metric.
8. Every paired report carries the effect size, minimum detectable effect,
   standard error, exact sign test and a `per_state` audit table, so the
   statistics can be recomputed from the committed JSON.
9. No confidence percentage is emitted; policy probabilities are labelled as
   sampling scores.

### 10.3 If PPO is to be revisited

Do not add measured score or outcomes as features — that leaks the evaluation
target. A genuine attempt needs:

- a target the deterministic argmin does not already solve, such as a
  longer-horizon or counterfactual outcome measured after the action;
- enough paired states to detect the intended effect: about **12,400** for a
  one-point effect at 80% power (16,547 at 90%) given the observed 39.684-point
  standard deviation, and about **185,080** for the observed 0.258-point effect —
  not ~400 transitions;
- a paired comparison against the deterministic selection, not only against the
  1.0.0 checkpoint;
- the same machine-checked gate, with the interval, sign test, per-family
  deltas, effect size and minimum detectable effect reported.

Until those hold, retraining PPO is not a good use of effort and should not block
the recommendation path.
