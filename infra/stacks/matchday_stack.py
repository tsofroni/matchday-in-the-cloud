"""MatchdayStack: what bills per hour, plus what is bound to it. Deployed per session.

The only resource billed by the hour is the provisioned 1-shard Kinesis stream (about $0.018 per
shard-hour in eu-central-1, even when idle). Since Phase 3 the stack also holds the two stream
consumers that cannot outlive the stream, both free while idle:
- the event source mapping that feeds the processor Lambda (CoreStack) from the stream,
- the Firehose delivery stream that archives every record to the archive bucket (CoreStack),
  billed per GB.

Everything in CoreStack is found by its fixed name (infra/stacks/names.py) or, for the archive
bucket, by an SSM parameter, so there is no cross-stack reference and this stack can be destroyed
at any time. Run `make matchday-down` after every session; the CoreStack watchdog emails you if
this stack lives longer than 6 hours.

Phase 6 adds three optional settings for the event source mapping, all defaulting to the Phase 3
values: processor_enabled (pause the Lambda consumer while the Fargate consumer runs the load
test), batch_size and batch_window_seconds (ADR 0007).
"""

from aws_cdk import ArnFormat, Aws, CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_iam as iam
from aws_cdk import aws_kinesis as kinesis
from aws_cdk import aws_kinesisfirehose as firehose
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_ssm as ssm
from constructs import Construct

from infra.stacks.names import (
    ARCHIVE_BUCKET_PARAM,
    ARCHIVE_DELIVERY_STREAM_NAME,
    ARCHIVE_ERROR_PREFIX,
    ARCHIVE_RAW_PREFIX,
    MATCHDAY_STACK_NAME,
    PROCESSOR_DLQ_NAME,
    PROCESSOR_FUNCTION_NAME,
)
from infra.stacks.names import STREAM_NAME as STREAM_NAME

STACK_NAME = MATCHDAY_STACK_NAME

# Event source mapping (Phase 3 requirements); Phase 6 can override them per deploy.
BATCH_SIZE = 100
BATCH_WINDOW_SECONDS = 1
MAX_BATCH_SIZE = 10_000  # Kinesis event source mapping limit
MAX_BATCH_WINDOW_SECONDS = 300
MAX_RETRIES = 3

# Firehose: flush every 60 s or 5 MB, whichever comes first.
ARCHIVE_BUFFER_SECONDS = 60
ARCHIVE_BUFFER_MB = 5


class MatchdayStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        processor_enabled: bool = True,
        batch_size: int = BATCH_SIZE,
        batch_window_seconds: int = BATCH_WINDOW_SECONDS,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)
        if not 1 <= batch_size <= MAX_BATCH_SIZE:
            raise ValueError(f"batch_size must be 1-{MAX_BATCH_SIZE}, got {batch_size}")
        if not 0 <= batch_window_seconds <= MAX_BATCH_WINDOW_SECONDS:
            raise ValueError(
                f"batch_window_seconds must be 0-{MAX_BATCH_WINDOW_SECONDS}, "
                f"got {batch_window_seconds}"
            )
        self._processor_enabled = processor_enabled
        self._batch_size = batch_size
        self._batch_window = batch_window_seconds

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

        self._add_processor_mapping(stream)
        self._add_archive(stream)

    def _add_processor_mapping(self, stream: kinesis.Stream) -> None:
        """Feed the processor from the stream. Deleted with the stream; the function stays."""
        lambda_.CfnEventSourceMapping(
            self,
            "ProcessorMapping",
            function_name=PROCESSOR_FUNCTION_NAME,
            event_source_arn=stream.stream_arn,
            # A fresh stream per session: read it from the start, so nothing is missed if the
            # replay starts before the mapping is enabled.
            starting_position="TRIM_HORIZON",
            enabled=self._processor_enabled,
            batch_size=self._batch_size,
            maximum_batching_window_in_seconds=self._batch_window,
            # One batch per shard at a time keeps the order of a match.
            parallelization_factor=1,
            function_response_types=["ReportBatchItemFailures"],
            bisect_batch_on_function_error=True,
            maximum_retry_attempts=MAX_RETRIES,
            destination_config=lambda_.CfnEventSourceMapping.DestinationConfigProperty(
                on_failure=lambda_.CfnEventSourceMapping.OnFailureProperty(
                    destination=self.format_arn(
                        service="sqs",
                        resource=PROCESSOR_DLQ_NAME,
                        arn_format=ArnFormat.NO_RESOURCE_NAME,
                    )
                )
            ),
        )

    def _add_archive(self, stream: kinesis.Stream) -> None:
        """Firehose: every record of the stream, gzipped JSON lines, one folder per day."""
        bucket_name = ssm.StringParameter.value_for_string_parameter(self, ARCHIVE_BUCKET_PARAM)
        bucket_arn = f"arn:{Aws.PARTITION}:s3:::{bucket_name}"

        log_group = logs.LogGroup(
            self,
            "ArchiveLogs",
            log_group_name=f"/aws/kinesisfirehose/{ARCHIVE_DELIVERY_STREAM_NAME}",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )
        log_stream = logs.LogStream(
            self,
            "ArchiveLogStream",
            log_group=log_group,
            log_stream_name="DestinationDelivery",
            removal_policy=RemovalPolicy.DESTROY,
        )

        role = iam.Role(
            self,
            "ArchiveRole",
            assumed_by=iam.ServicePrincipal("firehose.amazonaws.com"),
            description="Firehose reads matchday-events and writes the archive bucket",
        )
        policy = iam.Policy(
            self,
            "ArchivePolicy",
            roles=[role],
            statements=[
                iam.PolicyStatement(
                    actions=[
                        "kinesis:DescribeStream",
                        "kinesis:DescribeStreamSummary",
                        "kinesis:GetRecords",
                        "kinesis:GetShardIterator",
                        "kinesis:ListShards",
                    ],
                    resources=[stream.stream_arn],
                ),
                iam.PolicyStatement(
                    actions=[
                        "s3:GetBucketLocation",
                        "s3:ListBucket",
                        "s3:ListBucketMultipartUploads",
                    ],
                    resources=[bucket_arn],
                ),
                iam.PolicyStatement(
                    actions=["s3:PutObject", "s3:GetObject", "s3:AbortMultipartUpload"],
                    resources=[
                        f"{bucket_arn}/{ARCHIVE_RAW_PREFIX}*",
                        f"{bucket_arn}/{ARCHIVE_ERROR_PREFIX}*",
                    ],
                ),
                iam.PolicyStatement(
                    actions=["logs:PutLogEvents"],
                    resources=[
                        self.format_arn(
                            service="logs",
                            resource="log-group",
                            resource_name=f"{log_group.log_group_name}:log-stream:*",
                            arn_format=ArnFormat.COLON_RESOURCE_NAME,
                        )
                    ],
                ),
            ],
        )

        delivery = firehose.CfnDeliveryStream(
            self,
            "Archive",
            delivery_stream_name=ARCHIVE_DELIVERY_STREAM_NAME,
            delivery_stream_type="KinesisStreamAsSource",
            kinesis_stream_source_configuration=firehose.CfnDeliveryStream.KinesisStreamSourceConfigurationProperty(
                kinesis_stream_arn=stream.stream_arn, role_arn=role.role_arn
            ),
            extended_s3_destination_configuration=firehose.CfnDeliveryStream.ExtendedS3DestinationConfigurationProperty(
                bucket_arn=bucket_arn,
                role_arn=role.role_arn,
                # The publisher ends every record with a newline, so the files are JSON lines.
                prefix=f"{ARCHIVE_RAW_PREFIX}dt=!{{timestamp:yyyy-MM-dd}}/",
                error_output_prefix=(
                    f"{ARCHIVE_ERROR_PREFIX}!{{firehose:error-output-type}}/"
                    "dt=!{timestamp:yyyy-MM-dd}/"
                ),
                buffering_hints=firehose.CfnDeliveryStream.BufferingHintsProperty(
                    interval_in_seconds=ARCHIVE_BUFFER_SECONDS, size_in_m_bs=ARCHIVE_BUFFER_MB
                ),
                compression_format="GZIP",
                cloud_watch_logging_options=firehose.CfnDeliveryStream.CloudWatchLoggingOptionsProperty(
                    enabled=True,
                    log_group_name=log_group.log_group_name,
                    log_stream_name=log_stream.log_stream_name,
                ),
            ),
        )
        # Firehose checks its role when it is created.
        delivery.node.add_dependency(policy)
        CfnOutput(self, "ArchiveDeliveryStreamName", value=ARCHIVE_DELIVERY_STREAM_NAME)
