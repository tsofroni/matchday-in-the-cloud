"""MatchdayStack: only what bills per hour, deployed for a replay session and destroyed after.

Since Phase 2 that is exactly one resource: the provisioned 1-shard Kinesis stream
(about $0.018 per shard-hour in eu-central-1, even when idle). The publisher Lambda and the
Step Functions match clock live in CoreStack because they cost nothing while idle; they find
the stream by its fixed name, so there is no cross-stack reference and this stack can be
destroyed at any time. Run `make matchday-down` after every session; the CoreStack watchdog
emails you if this stack lives longer than 6 hours.
"""

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_kinesis as kinesis
from constructs import Construct

STACK_NAME = "MatchdayStack"
STREAM_NAME = "matchday-events"


class MatchdayStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)

        stream = kinesis.Stream(
            self,
            "EventStream",
            stream_name=STREAM_NAME,
            # Never on-demand: it bills about $0.04 per stream-hour even with no traffic.
            stream_mode=kinesis.StreamMode.PROVISIONED,
            shard_count=1,
            # 24 h is the minimum and included in the shard price; longer retention bills extra.
            retention_period=Duration.hours(24),
            # AWS-managed key aws/kinesis: no key fee, no key policy to maintain.
            encryption=kinesis.StreamEncryption.MANAGED,
            # Destroying the stack must delete the stream, or the shard keeps billing.
            removal_policy=RemovalPolicy.DESTROY,
        )
        CfnOutput(self, "StreamName", value=stream.stream_name)
        CfnOutput(self, "StreamArn", value=stream.stream_arn)
