"""Evaluate an existing PPO artifact against the baseline on identical states.

This is the read-only counterpart to ``train_ppo.py``. It loads a checkpoint,
records one paired trajectory with the reference policy as driver, scores both
policies on those exact states, and prints the promotion assessment. It never
writes a checkpoint and never modifies the baseline artifact.

Usage::

    PYTHONPATH=backend .venv/bin/python backend/ml/evaluate_ppo.py \
        --artifact backend/ml/artifacts/v2_candidate_feedfix \
        --output backend/ml/reports/v2_candidate_feedfix_paired.json
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from app.config import settings
from app.domain.ppo import PPOAgent
from ml import train_ppo as T


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifact", type=Path, required=True)
    parser.add_argument(
        "--reference-artifact",
        type=Path,
        default=settings.artifact_dir,
        help="Baseline checkpoint directory (read only).",
    )
    parser.add_argument(
        "--eval-seeds", type=int, nargs="+", default=[5000, 5001, 5002, 5003]
    )
    parser.add_argument("--eval-scenarios", nargs="*", default=None)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    candidate = PPOAgent(artifact_dir=args.artifact)
    if not candidate.available:
        raise SystemExit(f"Candidate artifact unavailable: {candidate.reason}")
    reference = PPOAgent(artifact_dir=args.reference_artifact)
    if not reference.available:
        raise SystemExit(f"Reference artifact unavailable: {reference.reason}")

    evaluation = T.evaluate(
        candidate.model,
        seeds=args.eval_seeds,
        scenarios=args.eval_scenarios,
        reference_model=reference.model,
        reference_label="baseline_v1",
    )
    assessment = T._assess_promotion(evaluation)
    evaluation["promotion_assessment"] = assessment
    evaluation["artifact"] = str(args.artifact)
    evaluation["candidate_model_version"] = candidate.model_version
    evaluation["reference_model_version"] = reference.model_version
    evaluation["reference_artifact"] = str(args.reference_artifact)

    print(json.dumps(evaluation, indent=2))
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(evaluation, indent=2))
        # Keep stdout valid JSON so the command can be piped.
        print(f"written to {args.output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
