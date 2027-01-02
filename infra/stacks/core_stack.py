"""CoreStack: always-on resources with near-zero idle cost.

Rule from CLAUDE.md: nothing that bills per hour lives here. That means:
- an AWS Budgets budget with email alerts (budgets without actions are free),
- a stack watchdog: an hourly Lambda that emails you if MatchdayStack (which holds the
  per-hour Kinesis shard) has been deployed for too long,
- from Phase 2: the match bucket, the publisher Lambda and the Step Functions match clock.
  They bill per request only, so they cost nothing between sessions. The publisher writes to
  the stream in MatchdayStack by its fixed name, without a cross-stack reference.
- from Phase 3: the processor Lambda and its DLQ, the DynamoDB match state, the MatchGoal rule
  (log group and email), and the archive bucket with its Glue table and Athena workgroup. The
  event source mapping and the Firehose delivery stream, which are bound to the stream, live in
  MatchdayStack and find these resources by name (ADR 0004).
- from Phase 5: the AppSync Events API the processor publishes to, and the catch-up Lambda behind
  a function URL. Both bill per request only. FanStack (the fan page's bucket and CloudFront
  distribution) finds the function URL through an SSM parameter (ADR 0006).
- from Phase 6: the load generator Lambda (synthetic tracking data into the stream, ADR 0007) and
  the goal commentary Lambda (Claude Haiku on Amazon Bedrock, ADR 0008). Both bill per call only.
"""

from pathlib import Path

import jsii
from aws_cdk import ArnFormat, CfnOutput, Duration, Expiration, Fn, RemovalPolicy, Stack
from aws_cdk import aws_appsync as appsync
from aws_cdk import aws_athena as athena
from aws_cdk import aws_budgets as budgets
from aws_cdk import aws_dynamodb as dynamodb
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_glue as glue
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_s3 as s3
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subs
from aws_cdk import aws_sqs as sqs
from aws_cdk import aws_ssm as ssm
from aws_cdk import aws_stepfunctions as sfn
from aws_cdk import aws_stepfunctions_tasks as tasks
from constructs import Construct

from infra.stacks.names import (
    ARCHIVE_BUCKET_PARAM,
    ARCHIVE_RAW_PREFIX,
    CATCHUP_FUNCTION_NAME,
    CATCHUP_URL_DOMAIN_PARAM,
    COMMENTARY_FUNCTION_NAME,
    EVENTS_API_NAME,
    LOADGEN_FUNCTION_NAME,
    MATCH_STATE_TABLE_NAME,
    MATCHDAY_STACK_NAME,
    PROCESSOR_DLQ_NAME,
    PROCESSOR_FUNCTION_NAME,
    STREAM_NAME,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
SERVICES_DIR = REPO_ROOT / "services"

# The publisher imports services.common.*, so its asset is the repo root reduced to services/.
SERVICES_PACKAGE_EXCLUDES = [
    "*",
    ".*",
    "!services",
    "!services/**",
    "**/__pycache__",
    "**/*.pyc",
]

# Public SSM parameter maintained by the Powertools team; resolved at deploy time to the
# latest AWS-managed Powertools v3 layer ARN for this region and architecture.
POWERTOOLS_LAYER_PARAM = "/aws/service/powertools/python/arm64/python3.13/latest"

WATCHDOG_FUNCTION_NAME = "matchday-stack-watchdog"
PUBLISHER_FUNCTION_NAME = "matchday-publisher"
MATCH_CLOCK_NAME = "matchday-match-clock"
BUDGET_NAME = "matchday-monthly"
GOALS_RULE_NAME = "matchday-goals"
GOALS_TOPIC_NAME = "matchday-goals"
GOALS_LOG_GROUP_NAME = "/aws/events/matchday-goals"
GOAL_SOURCE = "matchday.processor"  # same as services/processor/handler.py
GOAL_DETAIL_TYPE = "MatchGoal"
GLUE_DATABASE = "matchday"
GLUE_TABLE = "raw_events"
ATHENA_WORKGROUP = "matchday"
ATHENA_RESULTS_PREFIX = "athena-results/"
ATHENA_SCAN_LIMIT_BYTES = 100 * 1024 * 1024  # a match is about 1 MB; Athena bills at least 10 MB
ARCHIVE_START_DATE = "2026-12-01"
LIVE_NAMESPACE = "matches"  # same as services/common/live_event.py
# The fan page's API key is public (it is served to every browser) and can only subscribe. It
# expires this many days after each deploy of CoreStack; `make core-up` renews it.
API_KEY_DAYS = 7
# Phase 6: the commentary model on Amazon Bedrock and its own layer, built by `make layers`
# (infra/build_layers.py). In eu-central-1, Claude Haiku 5.5 runs only through an inference
# profile: `eu.` serves each request in one of these EU regions (AWS model card, January 2027).
DEFAULT_COMMENTARY_MODEL = "eu.anthropic.claude-haiku-5-5"
EU_PROFILE_REGIONS = (
    "eu-central-1",
    "eu-north-1",
    "eu-south-1",
    "eu-south-2",
    "eu-west-1",
    "eu-west-3",
)
PROFILE_PREFIXES = ("eu", "us", "global", "apac", "jp", "au", "ca", "in")
DEFAULT_COMMENTARY_LAYER_DIR = REPO_ROOT / "build" / "layers" / "commentary"

SHOTS_PER_TEAM_QUERY = f"""-- Shots and goals per team and match, from the raw archive.
-- The archive is at-least-once (a replayed match is archived twice), so count distinct events.
SELECT matchid,
       team,
       count(DISTINCT eventid) AS shots,
       count(DISTINCT CASE WHEN details.outcome = 'Goal' THEN eventid END) AS goals
FROM {GLUE_DATABASE}.{GLUE_TABLE}
WHERE type = 'Shot' AND period < 5
GROUP BY matchid, team
ORDER BY matchid, shots DESC
"""


@jsii.implements(events.IRuleTarget)
class _LogGroupTarget:
    """EventBridge target: a log group, without CDK's custom resource for the policy."""

    def __init__(self, stack: Stack, log_group: logs.LogGroup):
        self._arn = stack.format_arn(
            service="logs",
            resource="log-group",
            resource_name=log_group.log_group_name,
            arn_format=ArnFormat.COLON_RESOURCE_NAME,
        )

    def bind(self, _rule: events.IRule, _id: str | None = None) -> events.RuleTargetConfig:
        return events.RuleTargetConfig(arn=self._arn)


class CoreStack(Stack):
    def __init__(
        self,
        scope: Construct,
        construct_id: str,
        *,
        alert_email: str,
        forecast_threshold_usd: float = 5,
        actual_threshold_usd: float = 15,
        watchdog_max_age_hours: int = 6,
        commentary_layer_dir: Path = DEFAULT_COMMENTARY_LAYER_DIR,
        commentary_model: str = DEFAULT_COMMENTARY_MODEL,
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._add_budget(alert_email, forecast_threshold_usd, actual_threshold_usd)
        self.alerts_topic = self._add_alerts_topic(alert_email)
        self.watchdog = self._add_stack_watchdog(self.alerts_topic, watchdog_max_age_hours)
        self.match_bucket = self._add_match_bucket()
        self.publisher = self._add_publisher(self.match_bucket)
        self.match_clock = self._add_match_clock(self.publisher)
        self.state_table = self._add_state_table()
        self.processor_dlq = self._add_processor_dlq()
        self.processor = self._add_processor(
            self.match_bucket, self.state_table, self.processor_dlq
        )
        self.events_api, self.api_key = self._add_events_api()
        self._let_processor_publish(self.processor, self.events_api)
        self.catchup = self._add_catchup(self.state_table, self.events_api, self.api_key)
        self.goals_rule = self._add_goal_rule(alert_email)
        self.archive_bucket = self._add_archive_bucket()
        self._add_athena(self.archive_bucket)
        self.loadgen = self._add_loadgen()
        self.commentary = self._add_commentary(
            self.state_table, self.events_api, commentary_layer_dir, commentary_model
        )

    def _powertools_layer(self) -> lambda_.ILayerVersion:
        """One layer reference for every function in the stack."""
        existing = self.node.try_find_child("PowertoolsLayer")
        if existing is not None:
            return existing  # type: ignore[return-value]
        return lambda_.LayerVersion.from_layer_version_arn(
            self,
            "PowertoolsLayer",
            ssm.StringParameter.value_for_string_parameter(self, POWERTOOLS_LAYER_PARAM),
        )

    def _log_group(self, construct_id: str, name: str) -> logs.LogGroup:
        return logs.LogGroup(
            self,
            construct_id,
            log_group_name=name,
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )

    def _add_budget(self, email: str, forecast_usd: float, actual_usd: float) -> None:
        def notification(kind: str, threshold: float):
            return budgets.CfnBudget.NotificationWithSubscribersProperty(
                notification=budgets.CfnBudget.NotificationProperty(
                    notification_type=kind,
                    comparison_operator="GREATER_THAN",
                    threshold=threshold,
                    threshold_type="ABSOLUTE_VALUE",
                ),
                subscribers=[
                    budgets.CfnBudget.SubscriberProperty(subscription_type="EMAIL", address=email)
                ],
            )

        budgets.CfnBudget(
            self,
            "MonthlyBudget",
            budget=budgets.CfnBudget.BudgetDataProperty(
                budget_name=BUDGET_NAME,
                budget_type="COST",
                time_unit="MONTHLY",
                budget_limit=budgets.CfnBudget.SpendProperty(amount=actual_usd, unit="USD"),
                # Exclude credits and refunds: otherwise the promotional credits hide real
                # spend and the alert never fires while the credits last.
                cost_types=budgets.CfnBudget.CostTypesProperty(
                    include_credit=False,
                    include_refund=False,
                ),
            ),
            notifications_with_subscribers=[
                notification("FORECASTED", forecast_usd),
                notification("ACTUAL", actual_usd),
            ],
            # CfnBudget is not reached by the app-level Tags aspect, so tag it explicitly.
            resource_tags=[budgets.CfnBudget.ResourceTagProperty(key="project", value="matchday")],
        )

    def _add_alerts_topic(self, email: str) -> sns.Topic:
        topic = sns.Topic(self, "AlertsTopic", display_name="Matchday alerts")
        topic.add_subscription(subs.EmailSubscription(email))
        CfnOutput(self, "AlertsTopicArn", value=topic.topic_arn)
        return topic

    def _add_stack_watchdog(self, topic: sns.Topic, max_age_hours: int) -> lambda_.Function:
        log_group = self._log_group("StackWatchdogLogs", f"/aws/lambda/{WATCHDOG_FUNCTION_NAME}")
        powertools_layer = self._powertools_layer()

        fn = lambda_.Function(
            self,
            "StackWatchdog",
            function_name=WATCHDOG_FUNCTION_NAME,
            description=f"Emails an alert if {MATCHDAY_STACK_NAME} is up longer than "
            f"{max_age_hours} h",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="stack_watchdog.handler.lambda_handler",
            code=lambda_.Code.from_asset(str(SERVICES_DIR), exclude=["**/__pycache__", "**/*.pyc"]),
            layers=[powertools_layer],
            memory_size=128,
            timeout=Duration.seconds(10),
            tracing=lambda_.Tracing.ACTIVE,
            log_group=log_group,
            environment={
                "WATCHED_STACK_NAME": MATCHDAY_STACK_NAME,
                "MAX_AGE_HOURS": str(max_age_hours),
                "ALERTS_TOPIC_ARN": topic.topic_arn,
                "POWERTOOLS_SERVICE_NAME": "stack-watchdog",
                "POWERTOOLS_METRICS_NAMESPACE": "Matchday",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )

        # Least privilege: one read-only action on the one stack we watch, plus publish
        # to our own topic via the CDK grant method.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["cloudformation:DescribeStacks"],
                resources=[
                    self.format_arn(
                        service="cloudformation",
                        resource="stack",
                        resource_name=f"{MATCHDAY_STACK_NAME}/*",
                    )
                ],
            )
        )
        topic.grant_publish(fn)

        events.Rule(
            self,
            "StackWatchdogSchedule",
            description=f"Hourly check that {MATCHDAY_STACK_NAME} was not left running",
            schedule=events.Schedule.rate(Duration.hours(1)),
            targets=[targets.LambdaFunction(fn)],
        )

        CfnOutput(self, "StackWatchdogFunctionName", value=fn.function_name)
        return fn

    def _add_match_bucket(self) -> s3.Bucket:
        """Private bucket for converted matches (matches/<matchId>.json, about 1 MB each)."""
        bucket = s3.Bucket(
            self,
            "MatchBucket",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            # Deleted with CoreStack at the end of the project (empty it first, see setup guide).
            # No auto_delete_objects: it adds a helper Lambda with wildcard S3 permissions.
            removal_policy=RemovalPolicy.DESTROY,
        )
        CfnOutput(self, "MatchBucketName", value=bucket.bucket_name)
        return bucket

    def _add_publisher(self, bucket: s3.Bucket) -> lambda_.Function:
        fn = lambda_.Function(
            self,
            "Publisher",
            function_name=PUBLISHER_FUNCTION_NAME,
            description="Puts the events of one match minute into the Kinesis stream",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="services.publisher.handler.lambda_handler",
            code=lambda_.Code.from_asset(str(REPO_ROOT), exclude=SERVICES_PACKAGE_EXCLUDES),
            layers=[self._powertools_layer()],
            memory_size=256,
            timeout=Duration.seconds(30),
            tracing=lambda_.Tracing.ACTIVE,
            log_group=self._log_group("PublisherLogs", f"/aws/lambda/{PUBLISHER_FUNCTION_NAME}"),
            environment={
                "MATCH_BUCKET": bucket.bucket_name,
                "STREAM_NAME": STREAM_NAME,
                "POWERTOOLS_SERVICE_NAME": "publisher",
                "POWERTOOLS_METRICS_NAMESPACE": "Matchday",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )
        # Least privilege: read match files only, and write to the one stream by name.
        # The stream lives in MatchdayStack and may not exist; the ARN is built, not imported.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject"], resources=[bucket.arn_for_objects("matches/*")]
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["kinesis:PutRecords"],
                resources=[
                    self.format_arn(service="kinesis", resource="stream", resource_name=STREAM_NAME)
                ],
            )
        )
        CfnOutput(self, "PublisherFunctionName", value=fn.function_name)
        return fn

    def _add_match_clock(self, publisher: lambda_.Function) -> sfn.StateMachine:
        """Standard workflow: publish a minute, wait 60/speed seconds, repeat until full time."""
        publish = tasks.LambdaInvoke(
            self,
            "Publish minute",
            lambda_function=publisher,
            payload_response_only=True,
            retry_on_service_exceptions=True,
            comment="Puts all events of the current match minute into Kinesis",
        )
        wait = sfn.Wait(
            self,
            "Wait one match minute",
            time=sfn.WaitTime.seconds_path("$.waitSeconds"),
            comment="60 / speed seconds, e.g. 6 s at 10x",
        )
        full_time = sfn.Succeed(self, "Full time")
        definition = publish.next(
            sfn.Choice(self, "Final whistle?")
            .when(sfn.Condition.boolean_equals("$.done", True), full_time)
            .otherwise(wait.next(publish))
        )

        log_group = self._log_group("MatchClockLogs", f"/aws/vendedlogs/states/{MATCH_CLOCK_NAME}")
        machine = sfn.StateMachine(
            self,
            "MatchClock",
            state_machine_name=MATCH_CLOCK_NAME,
            state_machine_type=sfn.StateMachineType.STANDARD,
            definition_body=sfn.DefinitionBody.from_chainable(definition),
            comment="Matchday match clock: replays one match into Kinesis, minute by minute",
            # A real-time replay (speed 1) takes about 100 minutes.
            timeout=Duration.hours(3),
            tracing_enabled=True,
            logs=sfn.LogOptions(
                destination=log_group, level=sfn.LogLevel.ERROR, include_execution_data=False
            ),
        )
        CfnOutput(self, "MatchClockArn", value=machine.state_machine_arn)
        return machine

    # --- Phase 3: processing, match state, goals and the archive -----------------------------

    def _add_state_table(self) -> dynamodb.Table:
        """One item per match (STATE) plus one per key event (EVENT#<seq>#<eventId>)."""
        table = dynamodb.Table(
            self,
            "MatchState",
            table_name=MATCH_STATE_TABLE_NAME,
            partition_key=dynamodb.Attribute(name="pk", type=dynamodb.AttributeType.STRING),
            sort_key=dynamodb.Attribute(name="sk", type=dynamodb.AttributeType.STRING),
            # On-demand: no provisioned capacity billed per hour while idle.
            billing_mode=dynamodb.BillingMode.PAY_PER_REQUEST,
            encryption=dynamodb.TableEncryption.AWS_MANAGED,
            removal_policy=RemovalPolicy.DESTROY,
        )
        CfnOutput(self, "MatchStateTableName", value=table.table_name)
        return table

    def _add_processor_dlq(self) -> sqs.Queue:
        """On-failure destination of the event source mapping: pointers to skipped records."""
        queue = sqs.Queue(
            self,
            "ProcessorDlq",
            queue_name=PROCESSOR_DLQ_NAME,
            encryption=sqs.QueueEncryption.SQS_MANAGED,
            enforce_ssl=True,
            retention_period=Duration.days(14),
            removal_policy=RemovalPolicy.DESTROY,
        )
        CfnOutput(self, "ProcessorDlqUrl", value=queue.queue_url)
        return queue

    def _add_processor(
        self, bucket: s3.Bucket, table: dynamodb.Table, dlq: sqs.Queue
    ) -> lambda_.Function:
        fn = lambda_.Function(
            self,
            "Processor",
            function_name=PROCESSOR_FUNCTION_NAME,
            description="Reads the stream, keeps the match state, announces goals",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="services.processor.handler.lambda_handler",
            code=lambda_.Code.from_asset(str(REPO_ROOT), exclude=SERVICES_PACKAGE_EXCLUDES),
            layers=[self._powertools_layer()],
            memory_size=256,
            timeout=Duration.seconds(30),
            tracing=lambda_.Tracing.ACTIVE,
            log_group=self._log_group("ProcessorLogs", f"/aws/lambda/{PROCESSOR_FUNCTION_NAME}"),
            environment={
                "TABLE_NAME": table.table_name,
                "MATCH_BUCKET": bucket.bucket_name,
                "POWERTOOLS_SERVICE_NAME": "processor",
                "POWERTOOLS_METRICS_NAMESPACE": "Matchday",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )
        stream_arn = self.format_arn(
            service="kinesis", resource="stream", resource_name=STREAM_NAME
        )
        # The event source mapping in MatchdayStack polls the stream with this role.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "kinesis:DescribeStream",
                    "kinesis:DescribeStreamSummary",
                    "kinesis:GetRecords",
                    "kinesis:GetShardIterator",
                    "kinesis:ListShards",
                ],
                resources=[stream_arn],
            )
        )
        # Explicit item actions instead of grant_read_write_data: no batch or scan rights needed.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=[
                    "dynamodb:GetItem",
                    "dynamodb:PutItem",
                    "dynamodb:UpdateItem",
                    "dynamodb:Query",
                ],
                resources=[table.table_arn],
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["s3:GetObject"], resources=[bucket.arn_for_objects("matches/*")]
            )
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["events:PutEvents"],
                resources=[
                    self.format_arn(service="events", resource="event-bus", resource_name="default")
                ],
            )
        )
        # The on-failure destination is written with the function's role.
        fn.add_to_role_policy(
            iam.PolicyStatement(actions=["sqs:SendMessage"], resources=[dlq.queue_arn])
        )
        CfnOutput(self, "ProcessorFunctionName", value=fn.function_name)
        return fn

    def _add_goal_rule(self, email: str) -> events.Rule:
        """MatchGoal events go to a log group (timings) and to an email (the 'phone buzzes')."""
        log_group = self._log_group("GoalLogs", GOALS_LOG_GROUP_NAME)
        topic = sns.Topic(
            self,
            "GoalsTopic",
            topic_name=GOALS_TOPIC_NAME,
            display_name="Matchday goals",
            enforce_ssl=True,
        )
        topic.add_subscription(subs.EmailSubscription(email))

        detail = events.EventField.from_path
        message = events.RuleTargetInput.from_text(
            f"Goal! {detail('$.detail.team')} scores at {detail('$.detail.matchClock')}"
            f" ({detail('$.detail.player')}, {detail('$.detail.xgText')})."
            f" {detail('$.detail.homeTeam')}"
            f" {detail('$.detail.score.home')}-{detail('$.detail.score.away')}"
            f" {detail('$.detail.awayTeam')}."
        )
        rule = events.Rule(
            self,
            "GoalRule",
            rule_name=GOALS_RULE_NAME,
            description="MatchGoal events from the processor",
            event_pattern=events.EventPattern(source=[GOAL_SOURCE], detail_type=[GOAL_DETAIL_TYPE]),
            targets=[_LogGroupTarget(self, log_group), targets.SnsTopic(topic, message=message)],
        )
        # The log group lets EventBridge write to it. CDK's CloudWatchLogGroup target would do
        # this with a custom-resource Lambda; a plain resource policy needs no extra function.
        logs.ResourcePolicy(
            self,
            "GoalLogsPolicy",
            resource_policy_name="matchday-goals-from-eventbridge",
            policy_statements=[
                iam.PolicyStatement(
                    principals=[
                        iam.ServicePrincipal("events.amazonaws.com"),
                        iam.ServicePrincipal("delivery.logs.amazonaws.com"),
                    ],
                    actions=["logs:CreateLogStream", "logs:PutLogEvents"],
                    resources=[log_group.log_group_arn],
                )
            ],
        )
        CfnOutput(self, "GoalsTopicArn", value=topic.topic_arn)
        CfnOutput(self, "GoalsLogGroupName", value=log_group.log_group_name)
        return rule

    def _add_archive_bucket(self) -> s3.Bucket:
        """Raw stream archive (Firehose, raw/dt=YYYY-MM-DD/) and Athena query results."""
        bucket = s3.Bucket(
            self,
            "ArchiveBucket",
            block_public_access=s3.BlockPublicAccess.BLOCK_ALL,
            encryption=s3.BucketEncryption.S3_MANAGED,
            enforce_ssl=True,
            object_ownership=s3.ObjectOwnership.BUCKET_OWNER_ENFORCED,
            lifecycle_rules=[
                s3.LifecycleRule(
                    id="expire-athena-results",
                    prefix=ATHENA_RESULTS_PREFIX,
                    expiration=Duration.days(30),
                )
            ],
            # Same as the match bucket: empty it before destroying CoreStack (setup guide).
            removal_policy=RemovalPolicy.DESTROY,
        )
        # MatchdayStack's Firehose reads the name from here at deploy time: no export, and
        # no account ID baked into a fixed bucket name.
        ssm.StringParameter(
            self,
            "ArchiveBucketNameParam",
            parameter_name=ARCHIVE_BUCKET_PARAM,
            string_value=bucket.bucket_name,
            description="Archive bucket of the Matchday Firehose delivery stream",
        )
        CfnOutput(self, "ArchiveBucketName", value=bucket.bucket_name)
        return bucket

    def _add_athena(self, bucket: s3.Bucket) -> None:
        database = glue.CfnDatabase(
            self,
            "GlueDatabase",
            catalog_id=self.account,
            database_input=glue.CfnDatabase.DatabaseInputProperty(
                name=GLUE_DATABASE, description="Matchday in the Cloud: raw event archive"
            ),
        )
        raw_location = f"s3://{bucket.bucket_name}/{ARCHIVE_RAW_PREFIX}"
        column = glue.CfnTable.ColumnProperty
        details = (
            "struct<outcome:string,bodypart:string,shottype:string,technique:string,"
            "card:string,statsbombxg:double,recipient:string,replacement:string>"
        )
        table = glue.CfnTable(
            self,
            "RawEventsTable",
            catalog_id=self.account,
            database_name=GLUE_DATABASE,
            table_input=glue.CfnTable.TableInputProperty(
                name=GLUE_TABLE,
                description="Every record of the stream, as Firehose archived it (JSON lines)",
                table_type="EXTERNAL_TABLE",
                parameters={
                    "classification": "json",
                    "compressionType": "gzip",
                    # Partition projection: Athena computes the dt partitions itself, so no
                    # crawler (billed per DPU-hour) and no MSCK REPAIR are needed.
                    "projection.enabled": "true",
                    "projection.dt.type": "date",
                    "projection.dt.format": "yyyy-MM-dd",
                    "projection.dt.range": f"{ARCHIVE_START_DATE},NOW",
                    "projection.dt.interval": "1",
                    "projection.dt.interval.unit": "DAYS",
                    "storage.location.template": raw_location + "dt=${dt}/",
                },
                partition_keys=[column(name="dt", type="string")],
                storage_descriptor=glue.CfnTable.StorageDescriptorProperty(
                    location=raw_location,
                    input_format="org.apache.hadoop.mapred.TextInputFormat",
                    output_format="org.apache.hadoop.hive.ql.io.HiveIgnoreKeyTextOutputFormat",
                    serde_info=glue.CfnTable.SerdeInfoProperty(
                        serialization_library="org.openx.data.jsonserde.JsonSerDe",
                        # A poisoned record becomes a row of nulls instead of failing the query.
                        parameters={"ignore.malformed.json": "true"},
                    ),
                    columns=[
                        column(name="eventid", type="string"),
                        column(name="matchid", type="string"),
                        column(name="seq", type="int"),
                        column(name="matchclock", type="string"),
                        column(name="period", type="int"),
                        column(name="type", type="string"),
                        column(name="team", type="string"),
                        column(name="player", type="string"),
                        column(name="location", type="array<double>"),
                        column(name="details", type=details),
                        column(name="emittedat", type="string"),
                    ],
                ),
            ),
        )
        table.node.add_dependency(database)

        workgroup = athena.CfnWorkGroup(
            self,
            "AthenaWorkGroup",
            name=ATHENA_WORKGROUP,
            description="Matchday queries; results expire after 30 days",
            recursive_delete_option=True,
            work_group_configuration=athena.CfnWorkGroup.WorkGroupConfigurationProperty(
                enforce_work_group_configuration=True,
                # Guardrail: a query that would scan more than 100 MB is cancelled.
                bytes_scanned_cutoff_per_query=ATHENA_SCAN_LIMIT_BYTES,
                publish_cloud_watch_metrics_enabled=False,
                result_configuration=athena.CfnWorkGroup.ResultConfigurationProperty(
                    output_location=f"s3://{bucket.bucket_name}/{ATHENA_RESULTS_PREFIX}",
                    encryption_configuration=athena.CfnWorkGroup.EncryptionConfigurationProperty(
                        encryption_option="SSE_S3"
                    ),
                ),
            ),
        )
        query = athena.CfnNamedQuery(
            self,
            "ShotsPerTeamQuery",
            name="Shots per team",
            description="Phase 3 check: shots and goals per team from the raw archive",
            database=GLUE_DATABASE,
            work_group=ATHENA_WORKGROUP,
            query_string=SHOTS_PER_TEAM_QUERY,
        )
        query.node.add_dependency(workgroup)
        query.node.add_dependency(table)
        CfnOutput(self, "AthenaWorkGroupName", value=ATHENA_WORKGROUP)
        CfnOutput(self, "ShotsQueryId", value=query.attr_named_query_id)

    # --- Phase 5: live updates for the fan page ----------------------------------------------

    def _add_events_api(self) -> tuple[appsync.EventApi, appsync.CfnApiKey]:
        """AppSync Events: browsers subscribe with the API key, only IAM principals publish."""
        api_key = appsync.AppSyncAuthorizationType.API_KEY
        iam_auth = appsync.AppSyncAuthorizationType.IAM
        api = appsync.EventApi(
            self,
            "EventsApi",
            api_name=EVENTS_API_NAME,
            authorization_config=appsync.EventApiAuthConfig(
                auth_providers=[
                    appsync.AppSyncAuthProvider(
                        authorization_type=api_key,
                        api_key_config=appsync.AppSyncApiKeyConfig(
                            name="fan-page",
                            description="Public, subscribe-only key of the fan page",
                            expires=Expiration.after(Duration.days(API_KEY_DAYS)),
                        ),
                    ),
                    appsync.AppSyncAuthProvider(authorization_type=iam_auth),
                ],
                connection_auth_mode_types=[api_key, iam_auth],
                default_publish_auth_mode_types=[iam_auth],
                default_subscribe_auth_mode_types=[api_key],
            ),
        )
        self.live_namespace = appsync.ChannelNamespace(
            self,
            "MatchesNamespace",
            api=api,
            channel_namespace_name=LIVE_NAMESPACE,
            authorization_config=appsync.NamespaceAuthConfig(
                publish_auth_mode_types=[iam_auth], subscribe_auth_mode_types=[api_key]
            ),
        )
        CfnOutput(self, "EventsHttpDomain", value=api.http_dns)
        CfnOutput(self, "EventsRealtimeDomain", value=api.realtime_dns)
        return api, api.api_keys["fan-page"]

    def _let_processor_publish(self, processor: lambda_.Function, api: appsync.EventApi) -> None:
        processor.add_environment("EVENTS_HTTP_DOMAIN", api.http_dns)
        # appsync:EventPublish on the one namespace, nothing else.
        self.live_namespace.grant_publish(processor)

    def _add_catchup(
        self, table: dynamodb.Table, api: appsync.EventApi, key: appsync.CfnApiKey
    ) -> lambda_.Function:
        """State for a late joiner, behind CloudFront only (function URL with IAM auth)."""
        fn = lambda_.Function(
            self,
            "CatchUp",
            function_name=CATCHUP_FUNCTION_NAME,
            description="Current match state and key events for a fan page that joins late",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="services.catchup.handler.lambda_handler",
            code=lambda_.Code.from_asset(str(REPO_ROOT), exclude=SERVICES_PACKAGE_EXCLUDES),
            layers=[self._powertools_layer()],
            memory_size=256,
            timeout=Duration.seconds(5),
            tracing=lambda_.Tracing.ACTIVE,
            log_group=self._log_group("CatchUpLogs", f"/aws/lambda/{CATCHUP_FUNCTION_NAME}"),
            environment={
                "TABLE_NAME": table.table_name,
                "EVENTS_HTTP_DOMAIN": api.http_dns,
                "EVENTS_REALTIME_DOMAIN": api.realtime_dns,
                # Public by design: every browser needs it to subscribe (ADR 0006).
                "EVENTS_API_KEY": key.attr_api_key,
                "POWERTOOLS_SERVICE_NAME": "catchup",
                "POWERTOOLS_METRICS_NAMESPACE": "Matchday",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )
        # Read only: the STATE item and the event items of one match.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:Query"], resources=[table.table_arn]
            )
        )
        # AWS_IAM: only requests signed by CloudFront's origin access control get through;
        # FanStack adds the permission for its distribution.
        url = fn.add_function_url(auth_type=lambda_.FunctionUrlAuthType.AWS_IAM)
        # https://<id>.lambda-url.<region>.on.aws/ -> <id>.lambda-url.<region>.on.aws
        domain = Fn.select(2, Fn.split("/", url.url))
        ssm.StringParameter(
            self,
            "CatchUpUrlDomainParam",
            parameter_name=CATCHUP_URL_DOMAIN_PARAM,
            string_value=domain,
            description="Domain of the catch-up function URL, the fan page's /api/* origin",
        )
        CfnOutput(self, "CatchUpFunctionName", value=fn.function_name)
        return fn

    # --- Phase 6: load test and goal commentary ------------------------------------------------

    def _add_loadgen(self) -> lambda_.Function:
        """Synthetic tracking data into the stream, one load-test step per invocation (ADR 0007)."""
        fn = lambda_.Function(
            self,
            "LoadGen",
            function_name=LOADGEN_FUNCTION_NAME,
            description="Load test: N matches of synthetic tracking data into the 1-shard stream",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="services.loadgen.handler.lambda_handler",
            code=lambda_.Code.from_asset(str(REPO_ROOT), exclude=SERVICES_PACKAGE_EXCLUDES),
            layers=[self._powertools_layer()],
            # More memory is more CPU: building and sending 1,000+ records a second needs it.
            memory_size=1024,
            timeout=Duration.seconds(120),
            log_group=self._log_group("LoadGenLogs", f"/aws/lambda/{LOADGEN_FUNCTION_NAME}"),
            environment={
                "STREAM_NAME": STREAM_NAME,
                "POWERTOOLS_SERVICE_NAME": "loadgen",
                "POWERTOOLS_METRICS_NAMESPACE": "Matchday",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["kinesis:PutRecords"],
                resources=[
                    self.format_arn(service="kinesis", resource="stream", resource_name=STREAM_NAME)
                ],
            )
        )
        CfnOutput(self, "LoadGenFunctionName", value=fn.function_name)
        return fn

    def _bedrock_statements(self, model: str) -> list[iam.PolicyStatement]:
        """InvokeModel for this one model only (ADR 0008).

        With an inference profile ID (`eu.anthropic...`), the role needs the profile in this
        region and the foundation model in every region the profile may route to; the condition
        lets the foundation model be called only through that profile.
        """
        prefix, _, base = model.partition(".")
        if prefix not in PROFILE_PREFIXES:
            return [
                iam.PolicyStatement(
                    actions=["bedrock:InvokeModel"],
                    resources=[f"arn:aws:bedrock:{self.region}::foundation-model/{model}"],
                )
            ]
        profile_arn = self.format_arn(
            service="bedrock", resource="inference-profile", resource_name=model
        )
        regions = EU_PROFILE_REGIONS if prefix == "eu" else ("*",)
        return [
            iam.PolicyStatement(actions=["bedrock:InvokeModel"], resources=[profile_arn]),
            iam.PolicyStatement(
                actions=["bedrock:InvokeModel"],
                resources=[
                    f"arn:aws:bedrock:{region}::foundation-model/{base}" for region in regions
                ],
                conditions={"StringEquals": {"bedrock:InferenceProfileArn": profile_arn}},
            ),
        ]

    def _add_commentary(
        self, table: dynamodb.Table, api: appsync.EventApi, layer_dir: Path, model: str
    ) -> lambda_.Function:
        """One sentence per goal from Claude Haiku on Amazon Bedrock (ADR 0008)."""
        if not (layer_dir / "python").is_dir():
            raise FileNotFoundError(
                f"Commentary layer not found in {layer_dir}. Run `make layers` first."
            )
        layer = lambda_.LayerVersion(
            self,
            "CommentaryLayer",
            code=lambda_.Code.from_asset(str(layer_dir), exclude=[".requirements-sha256"]),
            compatible_runtimes=[lambda_.Runtime.PYTHON_3_13],
            compatible_architectures=[lambda_.Architecture.ARM_64],
            description="Anthropic SDK (Bedrock client) and Powertools for the commentary Lambda",
        )
        fn = lambda_.Function(
            self,
            "Commentary",
            function_name=COMMENTARY_FUNCTION_NAME,
            description="Writes a one-line AI commentary for each goal (Claude Haiku on Bedrock)",
            runtime=lambda_.Runtime.PYTHON_3_13,
            architecture=lambda_.Architecture.ARM_64,
            handler="services.commentary.handler.lambda_handler",
            code=lambda_.Code.from_asset(str(REPO_ROOT), exclude=SERVICES_PACKAGE_EXCLUDES),
            # Its own layer only, not the managed Powertools layer: no two copies of pydantic.
            layers=[layer],
            # CPU grows with memory: at 256 MB, loading the Anthropic SDK alone took most of 30 s.
            memory_size=1024,
            timeout=Duration.seconds(60),
            log_group=self._log_group("CommentaryLogs", f"/aws/lambda/{COMMENTARY_FUNCTION_NAME}"),
            environment={
                "TABLE_NAME": table.table_name,
                "EVENTS_HTTP_DOMAIN": api.http_dns,
                "COMMENTARY_MODEL": model,
                "POWERTOOLS_SERVICE_NAME": "commentary",
                "POWERTOOLS_METRICS_NAMESPACE": "Matchday",
                "POWERTOOLS_LOG_LEVEL": "INFO",
            },
        )
        # Read the goal's event item, write its commentary once.
        fn.add_to_role_policy(
            iam.PolicyStatement(
                actions=["dynamodb:GetItem", "dynamodb:UpdateItem"], resources=[table.table_arn]
            )
        )
        for statement in self._bedrock_statements(model):
            fn.add_to_role_policy(statement)
        self.live_namespace.grant_publish(fn)
        # EventBridge invokes it asynchronously: two retries, then the goal goes without one.
        self.goals_rule.add_target(
            targets.LambdaFunction(fn, retry_attempts=2, max_event_age=Duration.minutes(10))
        )
        CfnOutput(self, "CommentaryFunctionName", value=fn.function_name)
        return fn
