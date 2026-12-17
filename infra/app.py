#!/usr/bin/env python3
"""CDK entry point: CoreStack (always on) and MatchdayStack (deployed per replay session)."""

import os
import sys
from pathlib import Path

# `cdk synth` runs this file as a script; make the repo root importable so that
# `infra.*` resolves the same way it does in the tests.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import aws_cdk as cdk  # noqa: E402

from infra.stacks.core_stack import CoreStack  # noqa: E402
from infra.stacks.matchday_stack import MatchdayStack  # noqa: E402

REGION = "eu-central-1"


def build_app(app: cdk.App) -> cdk.App:
    """Add both stacks and the project tag to the given app."""
    budget_email = app.node.try_get_context("budgetEmail")
    if not budget_email:
        raise ValueError(
            "Missing CDK context 'budgetEmail'. Run e.g. make synth BUDGET_EMAIL=you@example.com"
        )

    # Account comes from the active AWS credentials; never hard-coded or committed.
    env = cdk.Environment(account=os.getenv("CDK_DEFAULT_ACCOUNT"), region=REGION)

    CoreStack(
        app,
        "CoreStack",
        env=env,
        alert_email=budget_email,
        forecast_threshold_usd=float(app.node.try_get_context("budgetForecastUsd") or 5),
        actual_threshold_usd=float(app.node.try_get_context("budgetActualUsd") or 15),
        watchdog_max_age_hours=int(app.node.try_get_context("watchdogMaxAgeHours") or 6),
        description="Matchday in the Cloud: always-on core (budget, stack watchdog).",
    )
    MatchdayStack(
        app,
        "MatchdayStack",
        env=env,
        description="Matchday in the Cloud: per-session stream and match clock. Destroy after use.",
    )

    # Cost allocation tag on every taggable resource, set once for the whole app.
    cdk.Tags.of(app).add("project", "matchday")
    return app


if __name__ == "__main__":
    build_app(cdk.App()).synth()
