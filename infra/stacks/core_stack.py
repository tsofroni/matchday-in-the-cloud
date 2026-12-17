"""CoreStack: always-on resources with near-zero idle cost.

Rule from CLAUDE.md: nothing that bills per hour lives here. In Phase 0 that means:
- an AWS Budgets budget with email alerts (budgets without actions are free),
- a stack watchdog: an hourly Lambda that emails you if MatchdayStack (which holds the
  per-hour Kinesis shard from Phase 2 on) has been deployed for too long.
"""

from pathlib import Path

from aws_cdk import CfnOutput, Duration, RemovalPolicy, Stack
from aws_cdk import aws_budgets as budgets
from aws_cdk import aws_events as events
from aws_cdk import aws_events_targets as targets
from aws_cdk import aws_iam as iam
from aws_cdk import aws_lambda as lambda_
from aws_cdk import aws_logs as logs
from aws_cdk import aws_sns as sns
from aws_cdk import aws_sns_subscriptions as subs
from aws_cdk import aws_ssm as ssm
from constructs import Construct

from infra.stacks.matchday_stack import STACK_NAME as MATCHDAY_STACK_NAME

SERVICES_DIR = Path(__file__).resolve().parents[2] / "services"

# Public SSM parameter maintained by the Powertools team; resolved at deploy time to the
# latest AWS-managed Powertools v3 layer ARN for this region and architecture.
POWERTOOLS_LAYER_PARAM = "/aws/service/powertools/python/arm64/python3.13/latest"

WATCHDOG_FUNCTION_NAME = "matchday-stack-watchdog"
BUDGET_NAME = "matchday-monthly"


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
        **kwargs,
    ) -> None:
        super().__init__(scope, construct_id, **kwargs)

        self._add_budget(alert_email, forecast_threshold_usd, actual_threshold_usd)
        self.alerts_topic = self._add_alerts_topic(alert_email)
        self.watchdog = self._add_stack_watchdog(self.alerts_topic, watchdog_max_age_hours)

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
        log_group = logs.LogGroup(
            self,
            "StackWatchdogLogs",
            log_group_name=f"/aws/lambda/{WATCHDOG_FUNCTION_NAME}",
            retention=logs.RetentionDays.ONE_WEEK,
            removal_policy=RemovalPolicy.DESTROY,
        )

        powertools_layer = lambda_.LayerVersion.from_layer_version_arn(
            self,
            "PowertoolsLayer",
            ssm.StringParameter.value_for_string_parameter(self, POWERTOOLS_LAYER_PARAM),
        )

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
