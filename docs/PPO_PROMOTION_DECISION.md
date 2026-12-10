# PPO Promotion Decision Record

**Date:** 2026-12-10  
**Branch:** `role-separated-redesign`  
**Scope:** Whether any PPO candidate should replace the deployed checkpoint or
become part of the primary recommendation path.  
**Status:** Decision made and machine-checked. No checkpoint replaced.  
**Human authority:** The human controller remains the final decision-maker; PPO
output is advisory only.

---

## 1. Decision

**Do not promote any current PPO candidate. Retain PPO only as a clearly
labelled, non-primary alternative and remove it from the promotion path.** The
pipeline's deterministic, score-minimising recommendation is the recommendation
of record.

This decision is produced by `_assess_promotion` in
`backend/ml/train_ppo.py` from the evidence below. It is not a judgement call
about whether the policy "looks better", and the gate always reports
`baseline_checkpoint_replaced: false`.

| Candidate | Version | Promotion decision |
|---|---|---|
| Baseline `ppo_policy.pt` | `ppo-candidate-ranker-1.0.0` | Remains deployed, unchanged |
| `v2_candidate_feedfix` | `ppo-candidate-ranker-2.0.0` | **Rejected** |
| `v2_rewardfix` | `ppo-candidate-ranker-2.1.0` | **Rejected** |

Baseline SHA-256:
`852a515a64334f9647d59283a0392ac435eb5298c5a18a95d8a3ac58d317ee76`.

---

## 2. Headline evidence (89 paired held-out states)

Driver: baseline checkpoint. Every policy scored on the exact same recorded
states, seeds `5000–5003`, six held-out families. Lower score and regret are
better.

| Selection | Mean score | Mean regret | Mean delay | Mean residual |
|---|---:|---:|---:|---:|
| Deterministic pipeline minimum | **295.011** | **0.000** | 95.13 min | 7.89 |
| Baseline PPO 1.0.0 | 312.202 | 17.191 | 95.06 min | 10.08 |
| Candidate 2.0.0 | 311.944 | 16.933 | 109.24 min | 5.03 |
| Candidate 2.1.0 | 312.202 | 17.191 | 95.06 min | 10.08 |

The deterministic selection is the ceiling for this objective because
`generate_recommendation` sorts eligible candidates by measured score and selects
the minimum. 2.0.0 is 5.74% above that ceiling; the baseline and 2.1.0 are 5.83%
above it.

---

## 3. Statistical precision of the 2.0.0 "improvement"

Paired per-state regret difference (candidate minus reference; negative is
better), 89 states:

| Metric | Value |
|---|---:|
| Mean difference | −0.258 points |
| Sample standard deviation | 39.684 points |
| Standard error | 4.206 points |
| 95% bootstrap interval (5,000 resamples) | **−8.618 to +7.753** |
| t statistic | −0.061 |
| p (normal approximation, two-sided) | 0.951 |
| Sign test: better / worse / tied | 37 / 43 / 9 |
| Exact sign-test p (two-sided) | 0.576 |
| Effect size (Cohen's d_z) | −0.0065 |
| Minimum detectable effect, 80% power | 11.785 points |
| Minimum detectable effect, 90% power | 13.635 points |
| n needed for a 1-point effect, 80% power | 12,361 |
| n needed for the observed 0.258-point effect, 80% power | 185,080 |

The interval includes zero by a wide margin, the sign test does not favour the
candidate, and the effect is 0.65% of one standard deviation. At 80% power the
study can only detect effects around 11.8 points. A 0.258-point mean change is
not evidence of a better policy.

Top-1 is also reported two ways because 39 of 89 states have multiple candidates
tied at the best measured score:

| Metric | Baseline | 2.0.0 | 2.1.0 |
|---|---:|---:|---:|
| Strict top-1 (exact candidate id) | 26.97% | 43.82% | 31.46% |
| Tie-aware top-1 (equal score counts) | 37.08% | 43.82% | 37.08% |

The strict 16.85 pp gap shrinks to 6.74 pp when equal-score ties are counted.
The 2.1.0 policy matches the baseline's measured outcomes exactly but selects
different tied candidates, which is why its strict top-1 differs while its
tie-aware figure and measured score are identical.

---

## 4. Per-family precision

Candidate 2.0.0 minus baseline, by held-out family:

| Family | States | Reference mean | Mean delta | Relative | Better / worse / tied |
|---|---:|---:|---:|---:|---:|
| `double_line_overtaking` | 16 | 146.688 | −15.94 | −10.87% | 8 / 8 / 0 |
| `junction_congestion` | 16 | 187.250 | **+29.44** | **+15.72%** | 0 / 14 / 2 |
| `maintenance_window` | 16 | 95.688 | −11.75 | −12.28% | 12 / 0 / 4 |
| `cascading_delay` | 16 | 252.500 | **+20.50** | **+8.12%** | 0 / 16 / 0 |
| `disruption_recovery` | 9 | 140.778 | −0.44 | −0.32% | 5 / 1 / 3 |
| `time_varying_demand` | 16 | 975.312 | −23.44 | −2.40% | 12 / 4 / 0 |

Two families regress by more than 5% while four improve. A mean-only rule would
approve a policy that is materially worse in one third of the held-out families.

---

## 5. Why each candidate fails

| Check | Threshold | 2.0.0 | 2.1.0 |
|---|---|---|---|
| Paired regret CI excludes zero | required | Fail (−8.618 to +7.753) | Fail (0.0 to 0.0) |
| Exact sign test favours candidate | p < 0.05 | Fail (p=0.576, 37 better / 43 worse) | Fail (0 non-tied) |
| Mean delay vs reference | ≤ +5% | Fail (+14.92%) | Pass (0.00%) |
| Mean score vs deterministic ceiling | ≤ +5% | Fail (+5.74%) | Fail (+5.83%) |
| Per-family regression | no family > +5% | Fail (2 families) | Pass (0 families) |
| Mean inference time | ≤ 3× reference | Pass | Pass |

2.0.0 fails five independent checks. 2.1.0 fails because it is statistically
identical to the baseline and still materially above the deterministic ceiling.
More training data would not create headroom for 2.1.0 under the current
objective: the deterministic selection already attains zero regret, so the best
possible PPO ranker could only match it.

---

## 6. Enforced promotion gate

`_assess_promotion` rejects a candidate unless all of the following hold:

1. The 95% paired bootstrap interval of the regret difference excludes zero.
2. The exact sign test favours the candidate at p < 0.05 when there are at
   least 10 non-tied pairs.
3. Mean measured delay is no more than 5% above the reference.
4. Mean score is no more than 5% above the pipeline's deterministic selection.
5. No held-out family is more than 5% above its reference mean score.
6. Mean inference time is no more than 3× the reference.
7. An engineer explicitly reviews and performs the replacement.

The gate emits `decision: PROMOTE | DO_NOT_PROMOTE`, the reasons, the evidence
(CI, sign test, effect size, minimum detectable effect, deterministic margin) and
the thresholds. It never writes to the baseline checkpoint. The ceiling check is
a materiality guard: passing it means the candidate is not materially worse than
the deterministic selection, not that it is better. PPO is never the primary
recommendation.

### 6.1 Limitations of this evidence

- The comparison covers 89 paired synthetic states from six held-out families,
  driven by the baseline checkpoint. It is not evidence about real railway data.
- Per-family samples are small (9–16 states). The +5% family guard is a
  descriptive materiality check, not a per-family significance test.
- The score is the project's weighted-delay-plus-residual-penalty objective. The
  ceiling argument depends on that objective; a different objective would need a
  fresh ceiling and a fresh paired study.
- The 5% delay, 5% score and 5% family thresholds are explicit policy choices,
  not natural constants, and should be reviewed at protocol changes.
- Inference timing is single-threaded CPU timing on one machine, not a
  production latency claim.

---

## 7. What would change this decision

The decision is falsifiable. PPO could be reconsidered only if all hold:

1. The objective is changed so the deterministic argmin does not already solve
   it — for example a longer-horizon or counterfactual outcome measured after
   the action. Adding measured score or outcome as a feature is not acceptable:
   it leaks the evaluation target and trivialises ranking.
2. A paired dataset is large enough for the intended effect: about 12,400 states
   for a one-point effect at 80% power at the observed variance, not ~400
   transitions.
3. The candidate is compared with the deterministic selection as well as the
   deployed checkpoint, and passes every gate in section 6.
4. The same evidence is committed as an auditable report, including `per_state`.

Until then, retraining PPO on the current objective cannot produce promotable
evidence.

---

## 8. Recommendations

| Priority | Recommendation | Reason |
|---|---|---|
| P0 | Keep the deterministic recommendation primary; label PPO as a non-primary research signal anywhere it appears | It is the only selection with zero measured regret on the evaluation objective |
| P0 | Keep the promotion gate in the repository and run it for every future candidate | Prevents a mean-only or single-metric regression from being promoted |
| P0 | Never present policy probabilities as confidence percentages | They are sampling scores, not calibrated operational confidence |
| P1 | Do not retrain PPO on the current objective | The deterministic argmin leaves no measurable headroom |
| P1 | If research continues, define a new outcome-based target and collect ~12k paired states before training | The current study is powered only for ~11.8-point effects |
| P1 | Preserve PPO/CP-SAT disagreement in the UI as an advisory signal for humans | Disagreement can still be useful context, but must not imply authority |
| P2 | Review the 5% materiality thresholds at the next evaluation-protocol review | They are explicit policy choices, not natural constants |

---

## 9. Reproduction

```bash
# Paired evaluation of an existing artifact (read only, no retraining)
PYTHONPATH=backend .venv/bin/python backend/ml/evaluate_ppo.py \
  --artifact backend/ml/artifacts/v2_candidate_feedfix \
  --output backend/ml/reports/v2_candidate_feedfix_paired.json
PYTHONPATH=backend .venv/bin/python backend/ml/evaluate_ppo.py \
  --artifact backend/ml/artifacts/v2_rewardfix \
  --output backend/ml/reports/v2_rewardfix_paired.json

# Full backend suite
cd backend && ../.venv/bin/python -m pytest tests -q
```

The committed reports contain `paired_comparison.per_state`, so the mean,
standard deviation, bootstrap interval, sign test and per-family deltas can be
recomputed independently from the JSON.

---

## 10. Related records

- `docs/PPO_DELAY_REGRESSION_INVESTIGATION.md` — root-cause evidence.
- `docs/PPO_TRAINING_AND_EVALUATION.md` — protocol, metrics and corrections.
- `docs/PPO_BASELINE_RECONCILIATION.md` — historical baseline reconciliation.
- `docs/REGRESSION_TEST_RESULTS.md` — defects and protecting tests.
