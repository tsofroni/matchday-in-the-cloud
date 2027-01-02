"""LoadTestStack: one Fargate consumer, no NAT, no image build, scoped to the one stream."""

import json

import aws_cdk as cdk
import pytest
from aws_cdk.assertions import Match, Template

from infra.app import build_app
from infra.stacks.loadtest_stack import CONSUMER_SOURCE_FILE


@pytest.fixture(scope="module")
def template() -> Template:
    app = build_app(cdk.App(context={"budgetEmail": "test@example.com"}))
    return Template.from_stack(app.node.find_child("LoadTestStack"))


def test_no_nat_gateway_and_public_subnets_only(template):
    template.resource_count_is("AWS::EC2::NatGateway", 0)
    template.resource_count_is("AWS::EC2::EIP", 0)
    for subnet in template.find_resources("AWS::EC2::Subnet").values():
        assert subnet["Properties"]["MapPublicIpOnLaunch"] is True


def test_no_custom_resources_and_no_cross_stack_references(template):
    text = json.dumps(template.to_json())
    assert "Custom::" not in text
    assert "Fn::ImportValue" not in text


def test_task_is_small_arm64_and_runs_the_consumer_source(template):
    task = next(iter(template.find_resources("AWS::ECS::TaskDefinition").values()))["Properties"]
    assert task["Cpu"] == "256"
    assert task["Memory"] == "512"
    assert task["RuntimePlatform"] == {
        "CpuArchitecture": "ARM64",
        "OperatingSystemFamily": "LINUX",
    }
    container = task["ContainerDefinitions"][0]
    assert container["Image"] == "public.ecr.aws/lambda/python:3.13"
    assert container["EntryPoint"] == ["python3", "-c"]
    assert container["Command"] == [CONSUMER_SOURCE_FILE.read_text(encoding="utf-8")]
    assert {"Name": "STREAM_NAME", "Value": "matchday-events"} in container["Environment"]
    # The container definition must stay far below the 64 KiB task definition limit.
    assert len(json.dumps(task)) < 32_000


def test_one_task_at_a_time_with_a_public_ip(template):
    template.has_resource_properties(
        "AWS::ECS::Service",
        {
            "DesiredCount": 1,
            "LaunchType": "FARGATE",
            "DeploymentConfiguration": Match.object_like(
                {"MinimumHealthyPercent": 0, "MaximumPercent": 100}
            ),
            "NetworkConfiguration": {
                "AwsvpcConfiguration": Match.object_like({"AssignPublicIp": "ENABLED"})
            },
        },
    )


def test_security_group_allows_nothing_inbound_and_only_https_out(template):
    groups = [
        g["Properties"]
        for g in template.find_resources("AWS::EC2::SecurityGroup").values()
        if "Fargate consumer" in g["Properties"]["GroupDescription"]
    ]
    assert len(groups) == 1
    assert "SecurityGroupIngress" not in groups[0]
    egress = groups[0]["SecurityGroupEgress"]
    assert [(e["FromPort"], e["ToPort"]) for e in egress] == [(443, 443)]


def test_task_role_reads_only_the_stream_and_writes_only_project_metrics(template):
    roles = template.find_resources(
        "AWS::IAM::Role",
        {
            "Properties": {
                "AssumeRolePolicyDocument": Match.object_like(
                    {
                        "Statement": [
                            Match.object_like({"Principal": {"Service": "ecs-tasks.amazonaws.com"}})
                        ]
                    }
                )
            }
        },
    )
    policies = template.find_resources("AWS::IAM::Policy")
    task_policy = next(
        p["Properties"]["PolicyDocument"]["Statement"]
        for name, p in policies.items()
        if "TaskRole" in name and "Execution" not in name
    )
    assert roles
    by_action = {json.dumps(s["Action"]): s for s in task_policy}
    reads = next(s for s in task_policy if "kinesis:GetRecords" in s["Action"])
    assert "stream/matchday-events" in json.dumps(reads["Resource"])
    metrics = next(s for s in task_policy if s["Action"] == "cloudwatch:PutMetricData")
    assert metrics["Condition"] == {"StringEquals": {"cloudwatch:namespace": "Matchday"}}
    assert len(by_action) == 2


def test_logs_keep_7_days_and_are_deleted_with_the_stack(template):
    template.has_resource(
        "AWS::Logs::LogGroup",
        {
            "Properties": {"RetentionInDays": 7, "LogGroupName": "/ecs/matchday-fargate-consumer"},
            "DeletionPolicy": "Delete",
        },
    )


def test_project_tag_on_the_service(template):
    service = next(iter(template.find_resources("AWS::ECS::Service").values()))
    assert {"Key": "project", "Value": "matchday"} in service["Properties"]["Tags"]
