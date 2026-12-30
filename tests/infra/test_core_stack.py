"""CDK assertions for CoreStack: budget, tags, least privilege, log retention, cost rules."""

import json
from pathlib import Path

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from infra.app import build_app


@pytest.fixture(scope="module")
def template() -> Template:
    app = build_app(cdk.App(context={"budgetEmail": "test@example.com"}))
    return Template.from_stack(app.node.find_child("CoreStack"))


def test_budget_alerts_at_5_forecast_and_15_actual_without_credits(template):
    template.has_resource_properties(
        "AWS::Budgets::Budget",
        {
            "Budget": Match.object_like(
                {
                    "BudgetType": "COST",
                    "TimeUnit": "MONTHLY",
                    "BudgetLimit": {"Amount": 15, "Unit": "USD"},
                    "CostTypes": Match.object_like({"IncludeCredit": False}),
                }
            ),
            "NotificationsWithSubscribers": [
                {
                    "Notification": {
                        "NotificationType": "FORECASTED",
                        "ComparisonOperator": "GREATER_THAN",
                        "Threshold": 5,
                        "ThresholdType": "ABSOLUTE_VALUE",
                    },
                    "Subscribers": [{"SubscriptionType": "EMAIL", "Address": "test@example.com"}],
                },
                {
                    "Notification": {
                        "NotificationType": "ACTUAL",
                        "ComparisonOperator": "GREATER_THAN",
                        "Threshold": 15,
                        "ThresholdType": "ABSOLUTE_VALUE",
                    },
                    "Subscribers": [{"SubscriptionType": "EMAIL", "Address": "test@example.com"}],
                },
            ],
        },
    )


def test_budget_carries_project_tag(template):
    template.has_resource_properties(
        "AWS::Budgets::Budget",
        {"ResourceTags": Match.array_with([{"Key": "project", "Value": "matchday"}])},
    )


def test_budget_email_is_required():
    with pytest.raises(ValueError, match="budgetEmail"):
        build_app(cdk.App())


def test_alerts_topic_has_email_subscription(template):
    template.has_resource_properties(
        "AWS::SNS::Subscription", {"Protocol": "email", "Endpoint": "test@example.com"}
    )


@pytest.mark.parametrize(
    "resource_type",
    ["AWS::Lambda::Function", "AWS::SNS::Topic", "AWS::IAM::Role", "AWS::Logs::LogGroup"],
)
def test_project_tag_on_resources(template, resource_type):
    resources = template.find_resources(resource_type)
    assert resources, f"expected at least one {resource_type}"
    for logical_id, resource in resources.items():
        tags = resource["Properties"].get("Tags", [])
        assert {"Key": "project", "Value": "matchday"} in tags, logical_id


def test_watchdog_lambda_settings(template):
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "FunctionName": "matchday-stack-watchdog",
            "Runtime": "python3.13",
            "Architectures": ["arm64"],
            "MemorySize": 128,
            "Timeout": 10,
            "TracingConfig": {"Mode": "Active"},
            "Layers": Match.any_value(),
        },
    )


def test_every_log_group_keeps_logs_7_days(template):
    log_groups = template.find_resources("AWS::Logs::LogGroup")
    assert log_groups
    for resource in log_groups.values():
        assert resource["Properties"]["RetentionInDays"] == 7


def test_watchdog_runs_hourly(template):
    template.has_resource_properties(
        "AWS::Events::Rule", {"ScheduleExpression": "rate(1 hour)", "State": "ENABLED"}
    )


def _statements(template):
    for policy in template.find_resources("AWS::IAM::Policy").values():
        yield from policy["Properties"]["PolicyDocument"]["Statement"]


def test_no_wildcard_iam_actions(template):
    for statement in _statements(template):
        actions = statement["Action"]
        actions = actions if isinstance(actions, list) else [actions]
        for action in actions:
            assert "*" not in action, f"wildcard action {action}"


def test_describe_stacks_scoped_to_matchday_stack(template):
    wanted = "cloudformation:DescribeStacks"
    statements = [s for s in _statements(template) if s["Action"] == wanted]
    assert len(statements) == 1
    resource = statements[0]["Resource"]
    assert "stack/MatchdayStack/*" in str(resource)


@pytest.mark.parametrize(
    "billed_per_hour",
    [
        "AWS::Kinesis::Stream",
        "AWS::EC2::NatGateway",
        "AWS::EC2::VPC",
        "AWS::EC2::VPCEndpoint",
        "AWS::SageMaker::Endpoint",
    ],
)
def test_nothing_billed_per_hour_in_core(template, billed_per_hour):
    template.resource_count_is(billed_per_hour, 0)


# --- Phase 2: match bucket, publisher Lambda and match clock (all free while idle) ---


def test_match_bucket_is_private_encrypted_and_tls_only(template):
    template.has_resource_properties(
        "AWS::S3::Bucket",
        {
            "PublicAccessBlockConfiguration": {
                "BlockPublicAcls": True,
                "BlockPublicPolicy": True,
                "IgnorePublicAcls": True,
                "RestrictPublicBuckets": True,
            },
            "BucketEncryption": Match.any_value(),
        },
    )
    template.has_resource_properties(
        "AWS::S3::BucketPolicy",
        {
            "PolicyDocument": {
                "Statement": Match.array_with(
                    [
                        Match.object_like(
                            {
                                "Effect": "Deny",
                                "Condition": {"Bool": {"aws:SecureTransport": "false"}},
                            }
                        )
                    ]
                )
            }
        },
    )


def test_publisher_lambda_settings(template):
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "FunctionName": "matchday-publisher",
            "Handler": "services.publisher.handler.lambda_handler",
            "Runtime": "python3.13",
            "Architectures": ["arm64"],
            "MemorySize": 256,
            "Timeout": 30,
            "TracingConfig": {"Mode": "Active"},
            "Layers": Match.any_value(),
            "Environment": {
                "Variables": Match.object_like(
                    {"STREAM_NAME": "matchday-events", "MATCH_BUCKET": Match.any_value()}
                )
            },
        },
    )


def _statement_with(template, action):
    found = [s for s in _statements(template) if s["Action"] == action]
    assert len(found) == 1, f"expected one statement with {action}"
    return found[0]


def test_publisher_writes_only_to_the_named_stream(template):
    resource = _statement_with(template, "kinesis:PutRecords")["Resource"]
    assert "stream/matchday-events" in str(resource)


def test_publisher_reads_only_match_files(template):
    resource = _statement_with(template, "s3:GetObject")["Resource"]
    assert "/matches/*" in str(resource)


def test_match_clock_is_a_standard_workflow_with_tracing_and_timeout(template):
    template.has_resource_properties(
        "AWS::StepFunctions::StateMachine",
        {
            "StateMachineName": "matchday-match-clock",
            "StateMachineType": "STANDARD",
            "TracingConfiguration": {"Enabled": True},
            "LoggingConfiguration": Match.object_like({"Level": "ERROR"}),
        },
    )


def _definition(template) -> dict:
    machine = next(iter(template.find_resources("AWS::StepFunctions::StateMachine").values()))
    parts = machine["Properties"]["DefinitionString"]["Fn::Join"][1]
    text = "".join(part if isinstance(part, str) else "LAMBDA_ARN" for part in parts)
    return json.loads(text)


def test_match_clock_loops_publish_wait_until_final_whistle(template):
    definition = _definition(template)
    states = definition["States"]
    assert definition["StartAt"] == "Publish minute"
    assert definition["TimeoutSeconds"] == 3 * 3600
    assert states["Publish minute"]["Next"] == "Final whistle?"
    choice = states["Final whistle?"]
    assert choice["Choices"] == [{"Variable": "$.done", "BooleanEquals": True, "Next": "Full time"}]
    assert choice["Default"] == "Wait one match minute"
    assert states["Wait one match minute"]["SecondsPath"] == "$.waitSeconds"
    assert states["Wait one match minute"]["Next"] == "Publish minute"
    assert states["Full time"]["Type"] == "Succeed"


def test_publisher_package_contains_only_services():
    context = {"budgetEmail": "test@example.com", "aws:cdk:enable-asset-metadata": True}
    app = build_app(cdk.App(context=context))
    assembly = app.synth()
    stack = assembly.get_stack_by_name("CoreStack")
    publisher = next(
        resource
        for resource in stack.template["Resources"].values()
        if resource["Type"] == "AWS::Lambda::Function"
        and resource["Properties"]["Handler"].startswith("services.publisher")
    )
    asset_dir = Path(assembly.directory) / publisher["Metadata"]["aws:asset:path"]
    top_level = {path.name for path in asset_dir.iterdir()}
    assert top_level == {"services"}
