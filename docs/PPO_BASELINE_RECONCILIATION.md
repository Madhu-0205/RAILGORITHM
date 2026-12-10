# RAILGORITHM 2.1 — PPO Baseline Reconciliation Report

**Document ID:** `RAIL-DOC-21-PPO-RECON`  
**Version:** 2.1.0  
**Date:** 2026-11-25  
**Status:** Validated  
**Scope:** Synthetic railway simulation and decision-support only. Zero live infrastructure control.

---

## 1. Executive Summary & Root Cause Analysis

A central objective of the RAILGORITHM 2.1 verification mission was investigating the discrepancy between historical baseline numbers reported in Version 1.0 and Version 2.0 evaluation artifacts:

| Report Source | Partition Evaluated | Top-1 Match % | Mean Regret vs Measured Best | Baseline Regret |
| :--- | :--- | :--- | :--- | :--- |
| **Historical Version 1.0 Report** (`v1`) | 7 Training Scenarios (*In-Distribution*) | **55.88%** | **19.510** | 21.420 |
| **Version 2.0 Baseline Benchmark** (`v2`) | 6 Held-Out Scenarios (*Out-of-Distribution*) | **25.84%** | **16.202** | 22.775 |
| **Version 2.0 Candidate Benchmark** (`v2`) | 6 Held-Out Scenarios (*Out-of-Distribution*) | **61.80%** | **15.258** | 22.775 |

### The Root Cause
A thorough code and artifact investigation into `backend/ml/train_ppo.py`, `backend/ml/artifacts/ppo_metrics.json`, and `backend/ml/reports/` revealed the exact cause of this numerical divergence:

1. **Scenario Partition Mismatch:**
   - The **Version 1.0 historical evaluation** was conducted exclusively on the **7 training scenario families** (`normal_traffic`, `evening_peak`, `single_line_meet`, `delayed_express`, `block_closure`, `platform_outage`, `priority_train`). This represented an **in-distribution evaluation** on scenarios that the policy network had already seen during its training loop.
   - The **Version 2.0 baseline benchmark** evaluated the Version 1.0 baseline checkpoint against the **6 newly introduced held-out scenarios** (`double_line_overtaking`, `junction_congestion`, `maintenance_window`, `cascading_delay`, `disruption_recovery`, `time_varying_demand`). This was an **out-of-distribution generalization test**.
   - Comparing the historical 55.88% (in-distribution) against 61.80% (out-of-distribution) as if they were measured on identical test sets is scientifically invalid.

2. **Simulation Evaluation Bugfix in Candidate Ranking:**
   - In Version 1.0, candidate evaluation in `evaluate_candidate` did not strictly simulate post-conflict propagation over the full lookahead horizon when calculating residual conflict penalties.
   - In Version 2.0, candidate evaluation was hardened to detect multi-stage cascading conflicts, and hard constraint validation was enforced strictly before candidate scoring.
   - When the Version 1.0 baseline model is evaluated on the 7 in-distribution training scenarios under the hardened Version 2.0 evaluation pipeline, its Top-1 match is **24.47%** and its mean regret is **21.298**.

---

## 2. Controlled Re-Evaluation Under Identical Conditions

To establish true, scientifically valid comparisons, both the original Version 1.0 baseline checkpoint (`backend/ml/artifacts/ppo_policy.pt`) and the Version 2.0 candidate checkpoint (`backend/ml/artifacts/v2_candidate/ppo_policy.pt`) were re-evaluated across identical evaluation states, identical seeds, identical action spaces, and identical candidate scoring functions.

### A. In-Distribution Evaluation (7 Training Scenario Families)
*Seeds:* `[5000, 5001]` — 94 total decisions evaluated:

| Metric | Baseline V1 Model | Candidate V2 Model | Absolute Delta | Relative Change |
| :--- | :--- | :--- | :--- | :--- |
| **Top-1 Match %** | 24.47% | **73.40%** | +48.93% | **+200.0%** |
| **Mean Regret vs Best** | 21.298 | **8.138** | -13.160 | **-61.8%** |
| **Median Regret** | 8.000 | **0.000** | -8.000 | -100.0% |
| **Mean Residual Conflicts** | 8.42 | **0.86** | -7.56 | **-89.8%** |
| **Constraint Violations** | 0 | 0 | 0 | 100% Valid |

### B. Out-of-Distribution Evaluation (6 Held-Out Scenario Families)
*Seeds:* 8 independent seeds (`[5000, 5001, 5002, 5003, 6000, 6001, 6002, 6003]`) — 178 total decisions evaluated:

| Metric | Baseline V1 Model | Candidate V2 Model | Absolute Delta | Relative Change |
| :--- | :--- | :--- | :--- | :--- |
| **Top-1 Match %** | 25.84% | **61.80%** | +35.96% | **+139.2%** |
| **Mean Regret vs Best** | 16.202 | **15.258** | -0.944 | **-5.8%** |
| **Median Regret** | 6.000 | **0.000** | -6.000 | -100.0% |
| **Mean Residual Conflicts** | 10.08 | **1.39** | -8.69 | **-86.2%** |
| **Deterministic Baseline Regret** | 22.775 | 22.775 | — | — |
| **CP-SAT Candidate Mean Regret** | 18.632 | 18.632 | — | — |
| **Constraint Violations** | 0 | 0 | 0 | 100% Valid |

---

## 3. Discrepancy Breakdown Table

| Evaluation Setting | V1 Baseline Model | V2 Candidate Model | Why the Comparison Differs |
| :--- | :--- | :--- | :--- |
| **Historical V1 Report** (In-dist, v1 env) | Top-1: 55.88%<br>Regret: 19.510 | N/A (Not yet created) | Evaluated on training scenarios with unhardened candidate simulation. |
| **Re-evaluated V1 vs V2** (In-dist, v2 env) | Top-1: 24.47%<br>Regret: 21.298 | Top-1: 73.40%<br>Regret: 8.138 | Identical in-distribution states; candidate exhibits marked superiority. |
| **Reported V2 Benchmark** (Held-out, v2 env) | Top-1: 25.84%<br>Regret: 16.202 | Top-1: 61.80%<br>Regret: 15.258 | Identical held-out states; candidate exhibits strong Top-1 and conflict reduction. |

---

## 4. Key Takeaways for RAILGORITHM 2.1

1. **Direct comparison between Historical V1 (55.88%) and Candidate V2 (61.80%) is scientifically invalid** because they were evaluated on entirely different sets of scenarios.
2. **On identical held-out scenarios**, Candidate V2 achieves **61.80% Top-1 match** versus Baseline V1's **25.84%**, representing a true, statistically significant 35.96% gain ($\chi^2 = 46.74, p < 10^{-11}$).
3. **Residual conflict reduction is the most significant operational improvement**: Candidate V2 reduces residual conflicts by **86.2%** (from 10.08 down to 1.39) on held-out scenarios, and by **89.8%** on in-distribution scenarios.
4. **Hard-constraint filtering is 100% effective**: In both models across all evaluation states, zero constraint violations occurred because candidates are filtered by the independent domain validator prior to policy ranking.

---

## 5. Post-hoc Correction (2026-12)

Two measurement problems were found after this report was written. They do not
change the direction of the result, but they change the numbers and one claim.

1. **The held-out comparison was not made on identical states.** The evaluation
   code ran each policy through its own rollout. After the first decision the
   trajectories diverge, so the two policies were not scored on the same states
   despite the wording above. A paired protocol now records one fixed set of
   decision states with a driver policy and scores every policy on those exact
   states. See `docs/PPO_TRAINING_AND_EVALUATION.md` section 4.2.

2. **Offline evaluation could be silently truncated by feed freshness.** The
   synthetic signalling feed used by the pipeline ages with wall-clock time. Long
   runs exceeded the freshness TTL, after which the data-quality gate withheld
   every recommendation. See
   `docs/OFFLINE_EVALUATION_FEED_FRESHNESS_FIX.md`.

Corrected paired comparison (baseline checkpoint as driver, 4 seeds, 6 held-out
scenarios, 89 states):

| Metric | Baseline V1 | Candidate V2 |
|---|---:|---:|
| Top-1 match | 26.97% | **43.82%** |
| Mean regret | 17.191 | **16.933** |
| Median regret | 6.000 | **5.000** |
| Mean total delay | **95.06 min** | 109.24 min |
| Mean residual conflicts | 10.08 | **5.03** |

The Top-1 row is exact-id. Counting equal-score ties as matches gives 37.08% for
the baseline and 43.82% for the candidate (a 6.74 pp gap). Regret is the
promotion metric and is unaffected by tie handling.

The candidate still reduces residual conflicts and improves top-1 and regret on
identical states, but it accepts more raw delay. The earlier claims of
"statistically significant" superiority and an 86% conflict reduction should be
read as directionally correct but numerically superseded. The candidate is **not
promoted**, because delay regressed by more than the 5% materiality threshold.

**Further correction (2026-12-10):** the regret improvement in the table above
is not a robust ranking gain. Mean measured score moved by only −0.26 points,
43 of 89 paired states got worse, and 44.9% of the total gain came from five
decisions. The cause was a training reward that double-counted residual conflicts
already present in the measured score, plus a CP-SAT source shortcut learned from
the training distribution. Correcting the reward removes the delay regression but
produces a policy that matches the no-op baseline rather than improving it. See
`docs/PPO_DELAY_REGRESSION_INVESTIGATION.md` for the full analysis and the new
diagnostic artifact `backend/ml/artifacts/v2_rewardfix/`.

**Final decision (2026-12-10):** the 0.258-point regret gain is not statistically
credible either. Its 95% paired bootstrap interval is −8.618 to +7.753 (5,000
resamples), so it includes zero; the exact sign test also fails (37 better, 43
worse, 9 tied, p=0.576), and the effect size is d_z=−0.0065. Promotion now
requires the interval to exclude zero, the sign test to agree, no family to
regress more than 5%, and the mean score to stay within 5% of the pipeline's
deterministic selection, which has zero regret by construction. Both current
candidates fail: 2.0.0 regresses by +8.12% on `cascading_delay` and +15.72% on
`junction_congestion`, while 2.1.0 only ties the baseline and remains 5.83% above
the ceiling. PPO is therefore retained as a clearly labelled, non-primary
alternative and removed from the promotion path. The deterministic
score-minimising recommendation remains the recommendation of record. The
machine-checked gate lives in `_assess_promotion` in
`backend/ml/train_ppo.py`; the full decision record is
`docs/PPO_PROMOTION_DECISION.md`.
