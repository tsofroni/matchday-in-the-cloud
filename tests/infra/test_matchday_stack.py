"""MatchdayStack: the 1-shard stream plus what is bound to it, all deleted on destroy."""

import json

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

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


def test_only_the_stream_and_its_consumers(template):
    types = sorted(r["Type"] for r in template.to_json()["Resources"].values())
    assert types == [
        "AWS::IAM::Policy",
        "AWS::IAM::Role",
        "AWS::Kinesis::Stream",
        "AWS::KinesisFirehose::DeliveryStream",
        "AWS::Lambda::EventSourceMapping",
        "AWS::Logs::LogGroup",
        "AWS::Logs::LogStream",
    ]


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


def test_nothing_is_retained_after_destroy(template):
    for logical_id, resource in template.to_json()["Resources"].items():
        assert resource.get("DeletionPolicy", "Delete") == "Delete", logical_id


def test_no_cross_stack_references(template):
    assert "Fn::ImportValue" not in json.dumps(template.to_json())


def test_stream_carries_project_tag(template):
    stream = next(iter(template.find_resources("AWS::Kinesis::Stream").values()))
    assert {"Key": "project", "Value": "matchday"} in stream["Properties"]["Tags"]


def test_processor_mapping_settings(template):
    template.has_resource_properties(
        "AWS::Lambda::EventSourceMapping",
        {
            "FunctionName": "matchday-processor",
            "EventSourceArn": Match.any_value(),
            "StartingPosition": "TRIM_HORIZON",
            "BatchSize": 100,
            "MaximumBatchingWindowInSeconds": 1,
            "ParallelizationFactor": 1,
            "FunctionResponseTypes": ["ReportBatchItemFailures"],
            "BisectBatchOnFunctionError": True,
            "MaximumRetryAttempts": 3,
        },
    )


def test_failed_records_go_to_the_named_dlq(template):
    mapping = next(iter(template.find_resources("AWS::Lambda::EventSourceMapping").values()))
    destination = mapping["Properties"]["DestinationConfig"]["OnFailure"]["Destination"]
    assert ":sqs:eu-central-1:" in json.dumps(destination)
    assert ":matchday-processor-dlq" in json.dumps(destination)


def test_archive_reads_the_stream_and_writes_daily_gzip_folders(template):
    template.has_resource_properties(
        "AWS::KinesisFirehose::DeliveryStream",
        {
            "DeliveryStreamName": "matchday-archive",
            "DeliveryStreamType": "KinesisStreamAsSource",
            "ExtendedS3DestinationConfiguration": Match.object_like(
                {
                    "Prefix": "raw/dt=!{timestamp:yyyy-MM-dd}/",
                    "ErrorOutputPrefix": Match.string_like_regexp(
                        r"^errors/!\{firehose:error-output-type\}/"
                    ),
                    "BufferingHints": {"IntervalInSeconds": 60, "SizeInMBs": 5},
                    "CompressionFormat": "GZIP",
                }
            ),
        },
    )


def test_archive_bucket_comes_from_ssm(template):
    params = template.to_json()["Parameters"]
    ssm = [p for p in params.values() if p.get("Default") == "/matchday/archive-bucket-name"]
    assert len(ssm) == 1
    assert ssm[0]["Type"] == "AWS::SSM::Parameter::Value<String>"


def test_archive_role_writes_only_archive_prefixes(template):
    policy = next(iter(template.find_resources("AWS::IAM::Policy").values()))
    statements = policy["Properties"]["PolicyDocument"]["Statement"]
    put = next(s for s in statements if "s3:PutObject" in s["Action"])
    resources = json.dumps(put["Resource"])
    assert "/raw/*" in resources and "/errors/*" in resources
    for statement in statements:
        actions = (
            statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
        )
        assert all("*" not in action for action in actions)


def test_archive_logs_keep_7_days(template):
    template.has_resource_properties("AWS::Logs::LogGroup", {"RetentionInDays": 7})


# --- Phase 6: optional mapping settings ---


def _mapping(context: dict) -> dict:
    app = build_app(cdk.App(context={"budgetEmail": "test@example.com", **context}))
    template = Template.from_stack(app.node.find_child("MatchdayStack"))
    return next(iter(template.find_resources("AWS::Lambda::EventSourceMapping").values()))[
        "Properties"
    ]


def test_mapping_is_enabled_by_default(template):
    props = next(iter(template.find_resources("AWS::Lambda::EventSourceMapping").values()))
    assert props["Properties"]["Enabled"] is True


def test_processor_can_be_paused_for_the_fargate_run():
    assert _mapping({"processorEnabled": "off"})["Enabled"] is False


def test_batch_size_and_window_come_from_context():
    props = _mapping({"processorBatchSize": "1000", "processorBatchWindow": "0"})
    assert props["BatchSize"] == 1000
    assert props["MaximumBatchingWindowInSeconds"] == 0


def test_batch_size_out_of_range_is_refused():
    with pytest.raises(ValueError, match="batch_size"):
        _mapping({"processorBatchSize": "20000"})
