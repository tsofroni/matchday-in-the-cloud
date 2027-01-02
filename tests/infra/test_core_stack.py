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
    [
        "AWS::Lambda::Function",
        "AWS::SNS::Topic",
        "AWS::IAM::Role",
        "AWS::Logs::LogGroup",
        "AWS::DynamoDB::Table",
        "AWS::SQS::Queue",
    ],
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
        "AWS::Glue::Crawler",
        # Bound to the stream: these belong in MatchdayStack (ADR 0003, 0004).
        "AWS::KinesisFirehose::DeliveryStream",
        "AWS::Lambda::EventSourceMapping",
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


def _function_statements(template, function_name: str) -> list[dict]:
    """Policy statements attached to the execution role of one function."""
    function = next(
        resource
        for resource in template.find_resources("AWS::Lambda::Function").values()
        if resource["Properties"].get("FunctionName") == function_name
    )
    role_id = function["Properties"]["Role"]["Fn::GetAtt"][0]
    statements = []
    for policy in template.find_resources("AWS::IAM::Policy").values():
        if {"Ref": role_id} in policy["Properties"]["Roles"]:
            statements.extend(policy["Properties"]["PolicyDocument"]["Statement"])
    return statements


def _statement_with(template, function_name: str, action: str) -> dict:
    found = [
        s
        for s in _function_statements(template, function_name)
        if action in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
    ]
    assert len(found) == 1, f"expected one statement with {action} for {function_name}"
    return found[0]


def test_publisher_writes_only_to_the_named_stream(template):
    resource = _statement_with(template, "matchday-publisher", "kinesis:PutRecords")["Resource"]
    assert "stream/matchday-events" in str(resource)


def test_publisher_reads_only_match_files(template):
    resource = _statement_with(template, "matchday-publisher", "s3:GetObject")["Resource"]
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


@pytest.mark.parametrize(
    "package",
    [
        "services.publisher",
        "services.processor",
        "services.catchup",
        "services.loadgen",
        "services.commentary",
    ],
)
def test_function_package_contains_only_services(package):
    context = {"budgetEmail": "test@example.com", "aws:cdk:enable-asset-metadata": True}
    app = build_app(cdk.App(context=context))
    assembly = app.synth()
    stack = assembly.get_stack_by_name("CoreStack")
    function = next(
        resource
        for resource in stack.template["Resources"].values()
        if resource["Type"] == "AWS::Lambda::Function"
        and resource["Properties"]["Handler"].startswith(package)
    )
    asset_dir = Path(assembly.directory) / function["Metadata"]["aws:asset:path"]
    top_level = {path.name for path in asset_dir.iterdir()}
    assert top_level == {"services"}
    # The processor scores shots with the exported coefficients (Phase 4, ADR 0005).
    assert (asset_dir / "services" / "common" / "xg_model.json").is_file()


# --- Phase 3: processor, match state, goals, archive (all free while idle) ---


def test_match_state_table_is_on_demand_with_pk_and_sk(template):
    template.has_resource(
        "AWS::DynamoDB::Table",
        {
            "Properties": Match.object_like(
                {
                    "TableName": "matchday-match-state",
                    "BillingMode": "PAY_PER_REQUEST",
                    "KeySchema": [
                        {"AttributeName": "pk", "KeyType": "HASH"},
                        {"AttributeName": "sk", "KeyType": "RANGE"},
                    ],
                }
            ),
            "DeletionPolicy": "Delete",
        },
    )


def test_processor_dlq_keeps_messages_14_days(template):
    template.has_resource_properties(
        "AWS::SQS::Queue",
        {
            "QueueName": "matchday-processor-dlq",
            "MessageRetentionPeriod": 14 * 24 * 3600,
            "SqsManagedSseEnabled": True,
        },
    )


def test_processor_lambda_settings(template):
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "FunctionName": "matchday-processor",
            "Handler": "services.processor.handler.lambda_handler",
            "Runtime": "python3.13",
            "Architectures": ["arm64"],
            "MemorySize": 256,
            "Timeout": 30,
            "TracingConfig": {"Mode": "Active"},
            "Layers": Match.any_value(),
            "Environment": {
                "Variables": Match.object_like(
                    {"TABLE_NAME": Match.any_value(), "MATCH_BUCKET": Match.any_value()}
                )
            },
        },
    )


@pytest.mark.parametrize(
    ("action", "resource_part"),
    [
        ("kinesis:GetRecords", "stream/matchday-events"),
        ("dynamodb:UpdateItem", "MatchState"),
        ("s3:GetObject", "/matches/*"),
        ("events:PutEvents", "event-bus/default"),
        ("sqs:SendMessage", "ProcessorDlq"),
    ],
)
def test_processor_permissions_are_scoped(template, action, resource_part):
    statement = _statement_with(template, "matchday-processor", action)
    assert resource_part in json.dumps(statement["Resource"])


def test_processor_cannot_scan_or_delete(template):
    actions = [
        action
        for statement in _function_statements(template, "matchday-processor")
        for action in (
            statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
        )
    ]
    assert "dynamodb:Scan" not in actions
    assert "dynamodb:DeleteItem" not in actions
    assert "kinesis:PutRecords" not in actions


def test_goal_rule_sends_match_goals_to_logs_email_and_commentary(template):
    rule = next(
        r
        for r in template.find_resources("AWS::Events::Rule").values()
        if r["Properties"].get("Name") == "matchday-goals"
    )
    props = rule["Properties"]
    assert props["EventPattern"] == {"source": ["matchday.processor"], "detail-type": ["MatchGoal"]}
    targets = props["Targets"]
    assert len(targets) == 3
    assert ":log-group:" in json.dumps(targets[0]["Arn"])
    assert "Commentary" in json.dumps(targets[2]["Arn"])
    assert targets[2]["RetryPolicy"] == {"MaximumEventAgeInSeconds": 600, "MaximumRetryAttempts": 2}
    assert "Goal!" in targets[1]["InputTransformer"]["InputTemplate"]
    assert "xgText" in json.dumps(targets[1]["InputTransformer"])
    template.has_resource_properties(
        "AWS::SNS::Subscription",
        {"Protocol": "email", "TopicArn": {"Ref": Match.string_like_regexp("GoalsTopic")}},
    )


def test_no_custom_resources(template):
    custom = [
        r["Type"]
        for r in template.to_json()["Resources"].values()
        if r["Type"].startswith("Custom::")
    ]
    assert custom == []


def test_goal_log_group_accepts_eventbridge(template):
    policy = next(iter(template.find_resources("AWS::Logs::ResourcePolicy").values()))
    assert "events.amazonaws.com" in json.dumps(policy["Properties"]["PolicyDocument"])


def test_archive_bucket_name_is_published_in_ssm(template):
    template.has_resource_properties(
        "AWS::SSM::Parameter",
        {"Name": "/matchday/archive-bucket-name", "Type": "String", "Value": Match.any_value()},
    )


def test_archive_bucket_expires_athena_results(template):
    template.has_resource_properties(
        "AWS::S3::Bucket",
        {
            "LifecycleConfiguration": {
                "Rules": [
                    Match.object_like(
                        {"Prefix": "athena-results/", "ExpirationInDays": 30, "Status": "Enabled"}
                    )
                ]
            }
        },
    )


def test_raw_events_table_uses_partition_projection(template):
    table = next(iter(template.find_resources("AWS::Glue::Table").values()))
    table_input = table["Properties"]["TableInput"]
    assert table_input["Name"] == "raw_events"
    params = table_input["Parameters"]
    assert params["projection.enabled"] == "true"
    assert params["projection.dt.type"] == "date"
    assert "raw/dt=${dt}/" in json.dumps(params["storage.location.template"])
    serde = table_input["StorageDescriptor"]["SerdeInfo"]
    assert serde["SerializationLibrary"] == "org.openx.data.jsonserde.JsonSerDe"
    columns = {c["Name"] for c in table_input["StorageDescriptor"]["Columns"]}
    assert {"eventid", "matchid", "team", "type", "details"} <= columns


def test_athena_workgroup_caps_each_query(template):
    template.has_resource_properties(
        "AWS::Athena::WorkGroup",
        {
            "Name": "matchday",
            "WorkGroupConfiguration": Match.object_like(
                {
                    "EnforceWorkGroupConfiguration": True,
                    "BytesScannedCutoffPerQuery": 100 * 1024 * 1024,
                }
            ),
        },
    )


def test_shots_query_dedupes_by_event_id(template):
    query = next(iter(template.find_resources("AWS::Athena::NamedQuery").values()))
    assert "count(DISTINCT eventid)" in query["Properties"]["QueryString"]
    assert query["Properties"]["WorkGroup"] == "matchday"


# --- Phase 5: AppSync Events and the catch-up Lambda (free while idle) ---


def test_events_api_lets_browsers_subscribe_and_only_iam_publish(template):
    template.has_resource_properties(
        "AWS::AppSync::Api",
        {
            "Name": "matchday-events-api",
            "EventConfig": Match.object_like(
                {
                    "DefaultPublishAuthModes": [{"AuthType": "AWS_IAM"}],
                    "DefaultSubscribeAuthModes": [{"AuthType": "API_KEY"}],
                }
            ),
        },
    )
    template.has_resource_properties(
        "AWS::AppSync::ChannelNamespace",
        {
            "Name": "matches",
            "PublishAuthModes": [{"AuthType": "AWS_IAM"}],
            "SubscribeAuthModes": [{"AuthType": "API_KEY"}],
        },
    )


def test_fan_page_api_key_expires_within_a_week(template):
    import time

    keys = list(template.find_resources("AWS::AppSync::ApiKey").values())
    assert len(keys) == 1
    expires = keys[0]["Properties"]["Expires"]
    assert 0 < expires - time.time() <= 7 * 24 * 3600 + 60


def test_processor_publishes_only_to_the_matches_namespace(template):
    statement = _statement_with(template, "matchday-processor", "appsync:EventPublish")
    assert "/channelNamespace/matches" in json.dumps(statement["Resource"])
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "FunctionName": "matchday-processor",
            "Environment": {
                "Variables": Match.object_like({"EVENTS_HTTP_DOMAIN": Match.any_value()})
            },
        },
    )


def test_catchup_lambda_settings(template):
    template.has_resource_properties(
        "AWS::Lambda::Function",
        {
            "FunctionName": "matchday-catchup",
            "Handler": "services.catchup.handler.lambda_handler",
            "Runtime": "python3.13",
            "Architectures": ["arm64"],
            "Timeout": 5,
            "TracingConfig": {"Mode": "Active"},
            "Environment": {
                "Variables": Match.object_like(
                    {
                        "TABLE_NAME": Match.any_value(),
                        "EVENTS_REALTIME_DOMAIN": Match.any_value(),
                        "EVENTS_API_KEY": Match.any_value(),
                    }
                )
            },
        },
    )


def test_catchup_only_reads_the_table(template):
    actions = sorted(
        action
        for statement in _function_statements(template, "matchday-catchup")
        for action in (
            statement["Action"] if isinstance(statement["Action"], list) else [statement["Action"]]
        )
    )
    assert [a for a in actions if not a.startswith("xray:")] == [
        "dynamodb:GetItem",
        "dynamodb:Query",
    ]


def test_catchup_url_needs_a_signed_request_and_is_published_in_ssm(template):
    template.has_resource_properties("AWS::Lambda::Url", {"AuthType": "AWS_IAM"})
    template.has_resource_properties(
        "AWS::SSM::Parameter", {"Name": "/matchday/catchup-url-domain"}
    )
    # No public invoke permission: only FanStack's distribution gets one. The two here are
    # EventBridge invoking the watchdog (schedule) and the commentary (MatchGoal rule).
    permissions = template.find_resources("AWS::Lambda::Permission").values()
    assert sorted(p["Properties"]["Principal"] for p in permissions) == [
        "events.amazonaws.com",
        "events.amazonaws.com",
    ]


# --- Phase 6: load generator and goal commentary (both free while idle) ---


def _function(template, name: str) -> dict:
    return next(
        r["Properties"]
        for r in template.find_resources("AWS::Lambda::Function").values()
        if r["Properties"].get("FunctionName") == name
    )


def test_loadgen_settings(template):
    props = _function(template, "matchday-loadgen")
    assert props["Handler"] == "services.loadgen.handler.lambda_handler"
    assert props["MemorySize"] == 1024
    assert props["Timeout"] == 120
    assert props["Architectures"] == ["arm64"]
    assert props["Environment"]["Variables"]["STREAM_NAME"] == "matchday-events"


def test_loadgen_only_writes_the_named_stream(template):
    statements = _function_statements(template, "matchday-loadgen")
    actions = sorted(
        a
        for s in statements
        for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
    )
    assert actions == ["kinesis:PutRecords"]
    resource = _statement_with(template, "matchday-loadgen", "kinesis:PutRecords")["Resource"]
    assert "stream/matchday-events" in json.dumps(resource)


def test_commentary_settings_and_own_layer(template):
    props = _function(template, "matchday-commentary")
    assert props["Handler"] == "services.commentary.handler.lambda_handler"
    # Enough CPU to load the SDK quickly; two 20 s model attempts fit in the timeout.
    assert (props["MemorySize"], props["Timeout"]) == (1024, 60)
    variables = props["Environment"]["Variables"]
    assert variables["COMMENTARY_MODEL"] == "eu.anthropic.claude-haiku-5-5"
    assert set(variables) >= {"TABLE_NAME", "EVENTS_HTTP_DOMAIN"}
    # Only its own layer (SDK + pinned Powertools), never the managed Powertools layer too.
    assert len(props["Layers"]) == 1
    assert "Ref" in props["Layers"][0]
    template.has_resource_properties(
        "AWS::Lambda::LayerVersion",
        {"CompatibleRuntimes": ["python3.13"], "CompatibleArchitectures": ["arm64"]},
    )


def _bedrock_statements(template):
    return [
        s
        for s in _function_statements(template, "matchday-commentary")
        if s["Action"] == "bedrock:InvokeModel"
    ]


def test_commentary_may_call_only_the_one_model_through_the_eu_profile(template):
    profile, model = _bedrock_statements(template)
    # The EU inference profile in this region ...
    assert "inference-profile/eu.anthropic.claude-haiku-5-5" in json.dumps(profile["Resource"])
    assert "Condition" not in profile
    # ... and the foundation model in each EU region it routes to, only through that profile.
    assert model["Resource"] == [
        f"arn:aws:bedrock:{region}::foundation-model/anthropic.claude-haiku-5-5"
        for region in (
            "eu-central-1",
            "eu-north-1",
            "eu-south-1",
            "eu-south-2",
            "eu-west-1",
            "eu-west-3",
        )
    ]
    condition = model["Condition"]["StringEquals"]["bedrock:InferenceProfileArn"]
    assert "inference-profile/eu.anthropic.claude-haiku-5-5" in json.dumps(condition)


def test_a_plain_model_id_gets_the_foundation_model_in_this_region_only():
    context = {"budgetEmail": "test@example.com", "commentaryModel": "anthropic.claude-haiku-4-5"}
    app = build_app(cdk.App(context=context))
    template = Template.from_stack(app.node.find_child("CoreStack"))
    (statement,) = _bedrock_statements(template)
    assert statement["Resource"] == (
        "arn:aws:bedrock:eu-central-1::foundation-model/anthropic.claude-haiku-4-5"
    )


def test_commentary_reads_and_updates_items_and_publishes_to_the_namespace(template):
    statements = _function_statements(template, "matchday-commentary")
    actions = sorted(
        a
        for s in statements
        for a in (s["Action"] if isinstance(s["Action"], list) else [s["Action"]])
    )
    assert actions == [
        "appsync:EventPublish",
        "bedrock:InvokeModel",
        "bedrock:InvokeModel",
        "dynamodb:GetItem",
        "dynamodb:UpdateItem",
    ]
    publish = _statement_with(template, "matchday-commentary", "appsync:EventPublish")
    assert "channelNamespace/matches" in json.dumps(publish["Resource"])


def test_commentary_model_comes_from_context():
    context = {"budgetEmail": "test@example.com", "commentaryModel": "anthropic.claude-haiku-4-5"}
    app = build_app(cdk.App(context=context))
    template = Template.from_stack(app.node.find_child("CoreStack"))
    props = _function(template, "matchday-commentary")
    assert props["Environment"]["Variables"]["COMMENTARY_MODEL"] == "anthropic.claude-haiku-4-5"


def test_missing_commentary_layer_says_how_to_build_it(tmp_path):
    context = {"budgetEmail": "test@example.com", "commentaryLayerDir": str(tmp_path / "none")}
    with pytest.raises(FileNotFoundError, match="make layers"):
        build_app(cdk.App(context=context))


def test_no_wildcard_actions_in_any_policy(template):
    for policy in template.find_resources("AWS::IAM::Policy").values():
        for statement in policy["Properties"]["PolicyDocument"]["Statement"]:
            actions = statement["Action"]
            for action in actions if isinstance(actions, list) else [actions]:
                assert "*" not in action, action
