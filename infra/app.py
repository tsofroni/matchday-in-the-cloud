#!/usr/bin/env python3
"""CDK entry point: CoreStack (always on), MatchdayStack (per session), FanStack (fan page),
LoadTestStack (Phase 6 load test only)."""

import os
import sys
from pathlib import Path

# `cdk synth` runs this file as a script; make the repo root importable so that
# `infra.*` resolves the same way it does in the tests.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import aws_cdk as cdk  # noqa: E402

from infra.stacks.core_stack import DEFAULT_COMMENTARY_MODEL, CoreStack  # noqa: E402
from infra.stacks.fan_stack import FanStack  # noqa: E402
from infra.stacks.loadtest_stack import LoadTestStack  # noqa: E402
from infra.stacks.matchday_stack import (  # noqa: E402
    BATCH_SIZE,
    BATCH_WINDOW_SECONDS,
    MatchdayStack,
)

REGION = "eu-central-1"
# Tests point this at a tiny stub, so a synth never copies the real 60 MB layer.
COMMENTARY_LAYER_ENV = "MATCHDAY_COMMENTARY_LAYER"


def _context_flag(app: cdk.App, key: str, default: bool) -> bool:
    value = app.node.try_get_context(key)
    if value is None or value == "":
        return default
    return str(value).lower() not in ("false", "off", "0", "no")


def build_app(app: cdk.App) -> cdk.App:
    """Add the four stacks and the project tag to the given app."""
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
        commentary_layer_dir=Path(
            app.node.try_get_context("commentaryLayerDir")
            or os.getenv(COMMENTARY_LAYER_ENV)
            or Path(__file__).resolve().parent.parent / "build" / "layers" / "commentary"
        ),
        commentary_model=app.node.try_get_context("commentaryModel") or DEFAULT_COMMENTARY_MODEL,
        description="Matchday in the Cloud: always-on core (budget, stack watchdog).",
    )
    MatchdayStack(
        app,
        "MatchdayStack",
        env=env,
        # Phase 6 knobs, all optional: make matchday-up PROCESSOR=off BATCH_SIZE=n BATCH_WINDOW=0
        processor_enabled=_context_flag(app, "processorEnabled", True),
        batch_size=int(app.node.try_get_context("processorBatchSize") or BATCH_SIZE),
        batch_window_seconds=int(
            app.node.try_get_context("processorBatchWindow")
            if app.node.try_get_context("processorBatchWindow") not in (None, "")
            else BATCH_WINDOW_SECONDS
        ),
        description="Matchday in the Cloud: per-session stream and match clock. Destroy after use.",
    )

    FanStack(
        app,
        "FanStack",
        env=env,
        # Set after subscribing the distribution to CloudFront's Free plan in the console, so a
        # redeploy keeps the web ACL the plan attached (make fan-up FAN_WEB_ACL=<arn>).
        web_acl_arn=app.node.try_get_context("fanWebAclArn") or None,
        description="Matchday in the Cloud: public fan page (S3 + CloudFront, Free plan).",
    )

    LoadTestStack(
        app,
        "LoadTestStack",
        env=env,
        description="Matchday in the Cloud: Fargate consumer for the load test. Destroy after use.",
    )

    # Cost allocation tag on every taggable resource, set once for the whole app.
    cdk.Tags.of(app).add("project", "matchday")
    return app


if __name__ == "__main__":
    build_app(cdk.App()).synth()
