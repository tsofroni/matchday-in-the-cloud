"""Stack watchdog: alerts only when MatchdayStack is older than the limit (moto, no real AWS)."""

import json
from dataclasses import dataclass
from datetime import timedelta

import boto3
import pytest
from moto import mock_aws
from moto.core import DEFAULT_ACCOUNT_ID
from moto.sns.models import sns_backends

from services.stack_watchdog import handler

REGION = "eu-central-1"
STACK = "MatchdayStack"
MINIMAL_TEMPLATE = json.dumps(
    {"Resources": {"Placeholder": {"Type": "AWS::SNS::Topic", "Properties": {}}}}
)


@dataclass
class FakeContext:
    function_name: str = "matchday-stack-watchdog"
    memory_limit_in_mb: int = 128
    invoked_function_arn: str = (
        f"arn:aws:lambda:{REGION}:{DEFAULT_ACCOUNT_ID}:function:matchday-stack-watchdog"
    )
    aws_request_id: str = "test-request-id"


@pytest.fixture
def aws(monkeypatch):
    with mock_aws():
        topic_arn = boto3.client("sns", region_name=REGION).create_topic(Name="alerts")["TopicArn"]
        monkeypatch.setenv("WATCHED_STACK_NAME", STACK)
        monkeypatch.setenv("MAX_AGE_HOURS", "6")
        monkeypatch.setenv("ALERTS_TOPIC_ARN", topic_arn)
        yield topic_arn


def sent_messages(topic_arn: str) -> list:
    return sns_backends[DEFAULT_ACCOUNT_ID][REGION].topics[topic_arn].sent_notifications


def deploy_watched_stack() -> None:
    boto3.client("cloudformation", region_name=REGION).create_stack(
        StackName=STACK, TemplateBody=MINIMAL_TEMPLATE
    )


def move_clock_forward(monkeypatch, hours: float) -> None:
    real_now = handler._now()
    monkeypatch.setattr(handler, "_now", lambda: real_now + timedelta(hours=hours))


def test_no_stack_means_no_alert(aws):
    result = handler.lambda_handler({}, FakeContext())

    assert result["status"] == "not-deployed"
    assert sent_messages(aws) == []


def test_young_stack_means_no_alert(aws, monkeypatch):
    deploy_watched_stack()
    move_clock_forward(monkeypatch, hours=2)

    result = handler.lambda_handler({}, FakeContext())

    assert result["status"] == "ok"
    assert sent_messages(aws) == []


def test_stack_older_than_limit_sends_one_alert(aws, monkeypatch):
    deploy_watched_stack()
    move_clock_forward(monkeypatch, hours=7)

    result = handler.lambda_handler({}, FakeContext())

    assert result["status"] == "alert-sent"
    messages = sent_messages(aws)
    assert len(messages) == 1
    assert "make matchday-down" in messages[0][1]


def test_deleted_stack_means_no_alert(aws, monkeypatch):
    deploy_watched_stack()
    boto3.client("cloudformation", region_name=REGION).delete_stack(StackName=STACK)
    move_clock_forward(monkeypatch, hours=7)

    result = handler.lambda_handler({}, FakeContext())

    assert result["status"] == "not-deployed"
    assert sent_messages(aws) == []


def test_test_event_always_sends_alert(aws):
    result = handler.lambda_handler({"test": True}, FakeContext())

    assert result["status"] == "test-alert-sent"
    assert len(sent_messages(aws)) == 1
