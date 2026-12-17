"""Stack watchdog: alert by email if MatchdayStack has been deployed for too long.

Triggered hourly by EventBridge. MatchdayStack holds everything that bills per hour
(from Phase 2 on: the provisioned Kinesis shard), so forgetting `make matchday-down`
is the most likely way to overspend. Invoke with {"test": true} to send a test email.
"""

import os
from datetime import UTC, datetime

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError

logger = Logger()
tracer = Tracer()
metrics = Metrics()


def _now() -> datetime:
    """Current time; a separate function so tests can move the clock."""
    return datetime.now(UTC)


def _stack_created_at(cfn, stack_name: str) -> datetime | None:
    """Creation time of the stack, or None if it does not exist (or is deleted)."""
    try:
        stacks = cfn.describe_stacks(StackName=stack_name)["Stacks"]
    except ClientError as err:
        if "does not exist" in err.response.get("Error", {}).get("Message", ""):
            return None
        raise
    if not stacks or stacks[0]["StackStatus"] == "DELETE_COMPLETE":
        return None
    return stacks[0]["CreationTime"]


def _publish(sns, topic_arn: str, subject: str, message: str) -> None:
    sns.publish(TopicArn=topic_arn, Subject=subject, Message=message)
    metrics.add_metric(name="WatchdogAlertSent", unit=MetricUnit.Count, value=1)


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics
def lambda_handler(event: dict, context: LambdaContext) -> dict:
    stack_name = os.environ["WATCHED_STACK_NAME"]
    max_age_hours = float(os.environ.get("MAX_AGE_HOURS", "6"))
    topic_arn = os.environ["ALERTS_TOPIC_ARN"]
    sns = boto3.client("sns")

    if isinstance(event, dict) and event.get("test"):
        _publish(
            sns,
            topic_arn,
            "Matchday watchdog: test alert",
            "This is a test alert from the Matchday stack watchdog. "
            "If you can read this, the alert email path works.",
        )
        logger.info("Test alert sent")
        return {"status": "test-alert-sent"}

    created_at = _stack_created_at(boto3.client("cloudformation"), stack_name)
    metrics.add_metric(
        name="MatchdayStackDeployed", unit=MetricUnit.Count, value=0 if created_at is None else 1
    )
    if created_at is None:
        logger.info("Watched stack not deployed", extra={"stack": stack_name})
        return {"status": "not-deployed"}

    age_hours = (_now() - created_at).total_seconds() / 3600
    metrics.add_metric(name="MatchdayStackAgeHours", unit=MetricUnit.Count, value=age_hours)

    if age_hours <= max_age_hours:
        logger.info("Watched stack is young enough", extra={"age_hours": round(age_hours, 2)})
        return {"status": "ok", "ageHours": round(age_hours, 2)}

    _publish(
        sns,
        topic_arn,
        f"Matchday: {stack_name} still running after {age_hours:.1f} h",
        f"{stack_name} was created {age_hours:.1f} hours ago (limit {max_age_hours:g} h).\n"
        "It holds resources that bill per hour. If your session is over, run:\n\n"
        "    make matchday-down BUDGET_EMAIL=<your email>\n",
    )
    logger.warning("Watched stack too old, alert sent", extra={"age_hours": round(age_hours, 2)})
    return {"status": "alert-sent", "ageHours": round(age_hours, 2)}
