"""MatchdayStack holds only the provisioned 1-shard Kinesis stream, deleted on destroy."""

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Template

from infra.app import build_app


@pytest.fixture(scope="module")
def stack():
    app = build_app(cdk.App(context={"budgetEmail": "test@example.com"}))
    return app.node.find_child("MatchdayStack")


@pytest.fixture(scope="module")
def template(stack) -> Template:
    return Template.from_stack(stack)


def test_stack_is_in_frankfurt(stack):
    assert stack.region == "eu-central-1"


def test_only_resource_is_the_stream(template):
    resources = template.to_json()["Resources"]
    assert [r["Type"] for r in resources.values()] == ["AWS::Kinesis::Stream"]


def test_stream_is_provisioned_one_shard_24h_managed_key(template):
    template.has_resource_properties(
        "AWS::Kinesis::Stream",
        {
            "Name": "matchday-events",
            "ShardCount": 1,
            "RetentionPeriodHours": 24,
            "StreamModeDetails": {"StreamMode": "PROVISIONED"},
            "StreamEncryption": {"EncryptionType": "KMS", "KeyId": "alias/aws/kinesis"},
        },
    )


def test_stream_is_deleted_with_the_stack(template):
    template.has_resource(
        "AWS::Kinesis::Stream", {"DeletionPolicy": "Delete", "UpdateReplacePolicy": "Delete"}
    )


def test_stream_carries_project_tag(template):
    stream = next(iter(template.find_resources("AWS::Kinesis::Stream").values()))
    assert {"Key": "project", "Value": "matchday"} in stream["Properties"]["Tags"]
