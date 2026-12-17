"""CDK assertions for CoreStack: budget, tags, least privilege, log retention, cost rules."""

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
