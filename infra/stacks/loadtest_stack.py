"""LoadTestStack: one small Fargate task that consumes the stream, for the Phase 6 comparison.

Deployed only for Part D of the load test and destroyed in the same session (`make loadtest-up`,
`make loadtest-down`). Billed per hour while it exists: the task (0.25 vCPU, 0.5 GB, arm64) and
its public IPv4 address, together about $0.015 an hour in eu-central-1.

No NAT gateway (it bills per hour and per GB): the VPC has public subnets only, and the task gets
a public IP to reach Kinesis and CloudWatch. Its security group allows no inbound traffic.

No container build: the project has no Docker. The task runs the public AWS Lambda Python base
image, which already contains boto3, and gets the consumer's source as its command
(`python3 -c <services/fargate_consumer/consumer.py>`). Nothing is pushed to ECR.

The stream is found by its fixed name (names.py), without a cross-stack reference (ADR 0007).
"""

from pathlib import Path

from aws_cdk import CfnOutput, RemovalPolicy, Stack
from aws_cdk import aws_ec2 as ec2
from aws_cdk import aws_ecs as ecs
from aws_cdk import aws_iam as iam
from aws_cdk import aws_logs as logs
from constructs import Construct

from infra.stacks.names import FARGATE_CLUSTER_NAME, FARGATE_SERVICE_NAME, STREAM_NAME

REPO_ROOT = Path(__file__).resolve().parents[2]
CONSUMER_SOURCE_FILE = REPO_ROOT / "services" / "fargate_consumer" / "consumer.py"
# Multi-arch public image (arm64 and x86_64) with Python 3.13 and boto3.
CONSUMER_IMAGE = "public.ecr.aws/lambda/python:3.13"
METRICS_NAMESPACE = "Matchday"


class LoadTestStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        vpc = ec2.Vpc(
            self,
            "Vpc",
            max_azs=1,
            nat_gateways=0,
            subnet_configuration=[
                ec2.SubnetConfiguration(
                    name="public", subnet_type=ec2.SubnetType.PUBLIC, cidr_mask=24
                )
            ],
            # True would add a custom-resource Lambda to empty the default security group.
            # Nothing uses that group here; the task has its own with no inbound rules.
            restrict_default_security_group=False,
        )
        security_group = ec2.SecurityGroup(
            self,
            "ConsumerSg",
            vpc=vpc,
            description="Fargate consumer: outbound HTTPS to AWS APIs only, nothing inbound",
            allow_all_outbound=False,
        )
        security_group.add_egress_rule(ec2.Peer.any_ipv4(), ec2.Port.tcp(443), "AWS APIs")

        cluster = ecs.Cluster(self, "Cluster", cluster_name=FARGATE_CLUSTER_NAME, vpc=vpc)

        task = ecs.FargateTaskDefinition(
            self,
            "ConsumerTask",
            cpu=256,
            memory_limit_mib=512,
            runtime_platform=ecs.RuntimePlatform(
                cpu_architecture=ecs.CpuArchitecture.ARM64,
                operating_system_family=ecs.OperatingSystemFamily.LINUX,
            ),
        )
        stream_arn = self.format_arn(
            service="kinesis", resource="stream", resource_name=STREAM_NAME
        )
        task.task_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=[
                    "kinesis:DescribeStream",
                    "kinesis:GetRecords",
                    "kinesis:GetShardIterator",
                    "kinesis:ListShards",
                ],
                resources=[stream_arn],
            )
        )
        # PutMetricData has no resource ARN; the condition limits it to the project namespace.
        task.task_role.add_to_principal_policy(
            iam.PolicyStatement(
                actions=["cloudwatch:PutMetricData"],
                resources=["*"],
                conditions={"StringEquals": {"cloudwatch:namespace": METRICS_NAMESPACE}},
            )
        )
        log_group = logs.LogGroup(
            self,
            "ConsumerLogs",
            log_group_name=f"/ecs/{FARGATE_SERVICE_NAME}",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )
        task.add_container(
            "consumer",
            image=ecs.ContainerImage.from_registry(CONSUMER_IMAGE),
            entry_point=["python3", "-c"],
            command=[CONSUMER_SOURCE_FILE.read_text(encoding="utf-8")],
            environment={"STREAM_NAME": STREAM_NAME, "PYTHONUNBUFFERED": "1"},
            logging=ecs.LogDrivers.aws_logs(stream_prefix="consumer", log_group=log_group),
        )

        service = ecs.FargateService(
            self,
            "ConsumerService",
            service_name=FARGATE_SERVICE_NAME,
            cluster=cluster,
            task_definition=task,
            desired_count=1,
            assign_public_ip=True,
            security_groups=[security_group],
            vpc_subnets=ec2.SubnetSelection(subnet_type=ec2.SubnetType.PUBLIC),
            # Never two consumers at once: a deploy stops the old task before starting a new one.
            min_healthy_percent=0,
            max_healthy_percent=100,
            circuit_breaker=ecs.DeploymentCircuitBreaker(enable=True, rollback=False),
        )
        CfnOutput(self, "ClusterName", value=cluster.cluster_name)
        CfnOutput(self, "ServiceName", value=service.service_name)
        CfnOutput(self, "LogGroupName", value=log_group.log_group_name)
