# RAILGORITHM 2.0 — PPO Training and Evaluation Report

**Model Version:** `ppo-candidate-ranker-2.0.0` (Candidate) vs `ppo-candidate-ranker-1.0.0` (Baseline)  
**Status:** Evaluated and Preserved  
**Artifact Locations:**
- Baseline Checkpoint: `backend/ml/artifacts/ppo_policy.pt`
- Baseline Metrics: `backend/ml/artifacts/ppo_metrics.json`
- Candidate Checkpoint: `backend/ml/artifacts/v2_candidate_feedfix/ppo_policy.pt`
- Candidate Comparison: `backend/ml/artifacts/v2_candidate_feedfix/ppo_metrics.json`

---

## 1. Role of PPO in RAILGORITHM

In RAILGORITHM, Reinforcement Learning via Proximal Policy Optimization (PPO) is strictly constrained:
1. **PPO does not create arbitrary actions** from continuous or open combinatorial spaces.
2. **PPO cannot override the Independent Validator**. Ineligible candidates failing hard constraints are filtered out prior to PPO ranking (`violation_attempts = 0`).
3. **PPO acts as a contextual candidate ranker**: given $K$ pre-validated candidates (holds, precedence rules, platform reassignments, and CP-SAT schedules), PPO scores each candidate based on global simulation state features and candidate-specific attributes.
4. **Disagreements are preserved**: when PPO's top choice differs from CP-SAT, the system flags `MODEL_DISAGREEMENT` and presents both options with their measured trade-offs.

---

## 2. Neural Architecture and State-Action Representation

### Observation Space
The policy network processes a two-component observation tuple:
- **Global Feature Vector ($\mathbb{R}^{10}$)**:
  1. `sim_time_fraction`: Current time within the 24-hour cycle.
  2. `active_trains_scaled`: Number of trains currently active in the section.
  3. `total_projected_delay_scaled`: Sum of unmitigated delays across all trains.
  4. `max_projected_delay_scaled`: Maximum single train delay.
  5. `conflict_count_scaled`: Total number of active and projected conflicts.
  6. `primary_severity_scaled`: Highest conflict severity in horizon (CRITICAL=1.0, HIGH=0.75, MEDIUM=0.5, LOW=0.25).
  7. `block_occupancy_fraction`: Ratio of occupied blocks to total blocks.
  8. `platform_occupancy_fraction`: Ratio of occupied platform tracks.
  9. `completion_fraction`: Ratio of trains that have completed their journey.
  10. `horizon_fraction`: Proportion of planning horizon elapsed.

- **Candidate Feature Matrix ($\mathbb{R}^{K \times 28}$)**:
  - One-hot action encodings (hold, precedence, platform reassign, schedule, do nothing).
  - Target train kinematics and priority (express, freight, delay, speed factor, remaining legs).
  - Conflict interaction indicators (single-line crossing, headway, platform capacity, junction, closure, delay risk).
  - Source indicators (heuristic, baseline, CP-SAT schedule).

### Policy Architecture
- **Global Encoder**: 2-layer MLP ($10 \to 64 \to 32$, ReLU).
- **Candidate Encoder**: 2-layer MLP ($28 \to 64 \to 32$, ReLU).
- **Interaction Layer**: Concatenates global representation ($32$) with each candidate embedding ($32$), yielding $64$-dim candidate representations.
- **Actor Head**: Linear layer ($64 \to 1$) producing candidate selection logits $\pi(a_k \mid s)$.
- **Critic Head**: Linear layer pooled across candidates producing scalar state-value estimate $V(s)$.

---

## 3. Training Protocol and Data Leakage Prevention

To guarantee rigorous evaluation without benchmark contamination:
- **Disjoint Scenario Partitioning**:
  - **Training Scenarios (7 v1 Families):** `normal_traffic`, `evening_peak`, `single_line_meet`, `delayed_express`, `block_closure`, `platform_outage`, `priority_train`.
  - **Held-Out Evaluation Scenarios (6 v2 Families):** `double_line_overtaking`, `junction_congestion`, `maintenance_window`, `cascading_delay`, `disruption_recovery`, `time_varying_demand`.
  - `leakage_check.train_and_eval_disjoint: true`: Held-out scenarios are never seen during training, reward shaping, or hyperparameter tuning.
- **Random Seeds**:
  - Training seeds: `1000 + iteration*100 + episode`
  - Evaluation seeds: `[5000, 5001, 5002, 5003]` (multi-seed evaluation).
- **Reward Function**:
  $$R(s, a) = \frac{\text{score}(\text{do nothing}) - \text{score}(a)}{\max(1,|\text{score}(\text{do nothing})|)} - c_{\text{step}}$$
  where the measured score already includes the severity-weighted residual-conflict
  penalty. Conflicts are counted once, through the score. An earlier version added
  a second `0.05 × residual_count` bonus, which double-counted conflicts and
  dominated the delay term; that defect is documented in
  `docs/PPO_DELAY_REGRESSION_INVESTIGATION.md`.

---

## 4. Empirical Evaluation Results

### 4.1 Evaluation protocols

Two protocols are reported, and they answer different questions:

- **Independent rollout** — each policy drives its own simulation. This measures
  end-to-end behaviour, but after the first decision the two policies can face
  different states, so it is not a fair ranking comparison.
- **Paired same-state evaluation** — one driver policy records a fixed sequence
  of decision states, then every policy is scored on those exact states. This is
  the basis for the promotion decision. The reference checkpoint is used as the
  driver so the recorded states stay close to the deployed baseline distribution.

The earlier Version 2.0 draft implicitly compared independent rollouts as if they
were identical states. That claim was incorrect. The paired protocol below
supersedes it. An additional defect in offline evaluation (wall-clock freshness
gating of the synthetic feed) is documented in
`docs/OFFLINE_EVALUATION_FEED_FRESHNESS_FIX.md`; before that fix, long training
runs could silently produce zero evaluable decisions.

### 4.2 Paired same-state comparison (89 decision states, 4 seeds)

Driver: baseline checkpoint `ppo-candidate-ranker-1.0.0`.
Candidate: `ppo-candidate-ranker-2.0.0`, trained only on the 7 Version 1.0
scenario families.

| Metric | Baseline V1 reference | Candidate V2 | Delta |
|---|---:|---:|---:|
| Decision states scored | 89 | 89 | identical |
| Top-1 match with best measured | 26.97% | **43.82%** | +16.85 pp |
| Mean regret vs best | 17.191 | **16.933** | +0.258 improvement |
| Median regret vs best | 6.000 | **5.000** | -1.000 |
| Mean measured total delay | **95.06 min** | 109.24 min | **+14.18 min worse** |
| Mean residual conflicts | 10.08 | **5.03** | -5.05 |
| Mean policy reward | -0.0095 | **+0.2374** | positive utility |
| Constraint-violation attempts | 0 | 0 | none |
| Ineligible candidates filtered | 8 | 8 | validation gate active |

The Top-1 row is the strict exact-id metric. 39 of the 89 states have multiple
candidates tied at the best measured score; counting a score tie as a match gives
37.08% for the baseline and 43.82% for the candidate, so the top-1 gap is
6.74 pp, not 16.85 pp. Regret is unaffected and remains the promotion metric.
New runs report both the strict and tie-aware figures.

The 0.258-point regret gain is **not statistically credible**. Bootstrapping the
paired per-state regret differences (5,000 resamples) gives a 95% interval of
**−8.618 to +7.753**, which includes zero. The sample standard deviation is
39.684 points (standard error 4.206), and the exact sign test does not favour the
candidate: 37 states better, 43 worse, 9 tied, p=0.576. The effect size is
d_z=−0.0065, and the study can only detect effects around 11.8 points at 80%
power. A one-point effect would need about 12,361 paired states at 80% power
(16,547 at 90%); the observed 0.258-point effect would need about 185,080. A
lower mean alone is no longer accepted as promotion evidence.

The candidate ranks the best measurable candidate more often and roughly halves
residual conflicts. It also accepts **more raw delay** to get there, because the
weighted score includes a conflict penalty. That trade-off is material and is not
hidden.

### 4.3 Paired breakdown by held-out scenario

| Scenario | States | Baseline top-1 | Candidate top-1 | Delta |
|---|---:|---:|---:|---:|
| `cascading_delay` | 16 | **75.00%** | 0.00% | -75.00 pp |
| `disruption_recovery` | 9 | 11.11% | **88.89%** | +77.78 pp |
| `double_line_overtaking` | 16 | 31.25% | **50.00%** | +18.75 pp |
| `junction_congestion` | 16 | **37.50%** | 12.50% | -25.00 pp |
| `maintenance_window` | 16 | 0.00% | **81.25%** | +81.25 pp |
| `time_varying_demand` | 16 | 0.00% | **50.00%** | +50.00 pp |

The improvement is not uniform. The candidate is materially worse on
`cascading_delay` and `junction_congestion`, which is why it is not promoted.

**Important correction (2026-12-10):** the regret gain in this table is not a
robust ranking improvement. On the same 89 paired states the mean measured score
moved by only −0.26 points; 37 states improved, **43 states got worse**, 9 tied,
and five decisions accounted for 44.9% of the total gain. The gain was produced
by a training reward that double-counted residual conflicts (they are already
inside the measured score), which trained the policy to minimise conflict count
at the cost of delay, and by a CP-SAT source shortcut learned from the training
distribution. See `docs/PPO_DELAY_REGRESSION_INVESTIGATION.md` for the full
evidence and the reward correction.

### 4.4 Independent-rollout behavioural benchmark

Run from `backend/ml/benchmark.py --ppo`, 6 held-out scenarios, seeds
`5000, 5001` (reports `backend/ml/reports/v2_feedfix_ppo.json` and
`v2_candidate_feedfix_ppo.json`):

| Metric | Baseline artifact | Candidate artifact |
|---|---:|---:|
| Decisions | 44 | 44 |
| Top-1 match | 25.00% | **65.91%** |
| Mean regret | 17.182 | **16.227** |
| Mean measured delay | **93.64 min** | 121.66 min |
| Mean residual conflicts | 10.32 | **1.34** |
| Mean inference time | ≈0.75 ms | ≈0.33 ms |
| Violation attempts | 0 | 0 |

On the Version 1.0 scenario-family benchmark (48 decisions), the candidate
reaches 75.00% top-1 versus 25.00% for the baseline. That is a training-fit
number, not generalisation evidence, and is labelled as such. A 14-scenario run
produces 92 decisions and the same qualitative trade-off: much lower residual
conflicts, materially higher raw delay.

### 4.5 Reward-correction candidate (`ppo-candidate-ranker-2.1.0`)

The reward defect described above was corrected and a new diagnostic candidate
was trained with identical hyperparameters and data into
`backend/ml/artifacts/v2_rewardfix/` (the baseline and the 2.0.0 artifact were
left untouched). Paired result on the same 89 states:

| Policy | Score | Regret | Total delay | Residual conflicts |
|---|---:|---:|---:|---:|
| Baseline 1.0.0 | 312.202 | 17.191 | 95.06 min | 10.08 |
| Candidate 2.0.0 | 311.944 | 16.933 | 109.24 min | 5.03 |
| Candidate 2.1.0 (reward fix) | 312.202 | 17.191 | 95.06 min | 10.08 |

The delay regression is gone, but the corrected policy chooses `DO_NOTHING` on
88 of 89 decisions and therefore matches, rather than improves on, the baseline
checkpoint. Its measured score, delay and residual count are identical to the
baseline. Strict top-1 is `31.46%` versus `26.97%` only because it selects
different candidates that tie on measured score; the tie-aware figure is
`37.08%` for both. The independent 44-decision benchmark
(`backend/ml/reports/v2_rewardfix_ppo.json`) shows the same result: `93.64 min`
mean delay and `310.432` mean score, identical to the baseline. It is not
promoted: paired regret is identical to the reference (CI `0.0 to 0.0`) and mean
score is `5.83%` above the deterministic ceiling (`295.011`).

This exposes a structural limit: the pipeline's primary deterministic
recommendation already selects the minimum-score candidate, so a perfect PPO
policy could only match it on this objective. The baseline checkpoint is also
effectively a no-op ranker (in all 88 paired states where a `DO_NOTHING`
candidate existed, its chosen candidate tied `DO_NOTHING`). See section 7 of the
investigation document for the implications.

### 4.6 Reproducibility and measurement notes

- All scores are measured on cloned synthetic simulations. Lower is better.
- Regret is the chosen score minus the best measured eligible score at the same
  recorded state.
- Inference time is single-threaded CPU inference on this machine, not a
  production latency claim.
- No calibrated confidence percentage is produced. Policy probabilities are
  sampling scores.
- Held-out scenarios remain small and synthetic; none of this is evidence of
  real-world generalisation.

---

## 5. Checkpoint Protection and Promotion Status

- **Baseline Protection:** `backend/ml/artifacts/ppo_policy.pt` has not been
  overwritten (SHA-256 `852a515a64334f9647d59283a0392ac435eb5298c5a18a95d8a3ac58d317ee76`).
- **Candidate Storage:** `backend/ml/artifacts/v2_candidate_feedfix/` is preserved with
  full metrics, including the paired comparison and promotion assessment.
- **Promotion assessment: NOT RECOMMENDED.** Paired regret improved by 0.258
  points, but the 95% paired bootstrap interval of that difference is −8.618 to
  +7.753 (it includes zero), mean measured delay rose from 95.06 to 109.24
  minutes (+14.9%), above the 5% materiality threshold, mean score is 5.74% above
  the deterministic ceiling, and two scenario families regressed. The apparent
  regret gain was also fragile (43 of 89 states got worse; see the correction in
  section 4.3) and came from a reward-shaping defect. The automated assessment in
  `ppo_metrics.json` records the same conclusion.
- **Reward-corrected diagnostic (`v2_rewardfix`, 2.1.0):** not promoted. It
  removes the delay regression but collapses to `DO_NOTHING` and does not
  improve the measured score (section 4.5).
- **Decision:** PPO is retained only as a clearly labelled, non-primary
  alternative and is removed from the promotion path. The pipeline's
  deterministic score-minimising recommendation is the recommendation of record.
- **Promotion rule (machine-checked in `_assess_promotion`):** a candidate
  replaces the deployed checkpoint only when
  1. the 95% paired bootstrap interval of the regret difference excludes zero,
  2. the exact sign test favours the candidate at p < 0.05 when there are at
     least 10 non-tied pairs,
  3. mean measured delay does not rise by more than 5% versus the reference,
  4. mean score is not more than 5% above the deterministic selection (the
     zero-regret ceiling for this objective),
  5. no held-out family regresses more than 5% against its reference mean score,
  6. mean inference time is not more than 3× the reference, and
  7. an engineer explicitly reviews and performs the replacement.

  2.0.0 fails checks 1, 2, 3, 4 and 5; 2.1.0 fails 1, 2 and 4. The gate always
  reports `baseline_checkpoint_replaced: false`; it never overwrites an artifact.
  The full decision record is `docs/PPO_PROMOTION_DECISION.md`.
