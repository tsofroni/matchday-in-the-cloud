"""Matchday in the Cloud: the serverless learning model, as built (Phases 0-6).

The orange cluster is MatchdayStack, the only part billed per hour. FanStack holds the public page
(CloudFront on the flat-rate Free plan with WAF, and its S3 bucket); every other AWS cluster belongs
to CoreStack, drawn as several groups so the data flows left to right. The second orange cluster is
LoadTestStack (Phase 6): one Fargate consumer, deployed only for a load-test session. Render with
`make diagrams`.
"""

from _common import (
    AWS_CLUSTER,
    BUILT,
    EDGE_ATTR,
    EXTERNAL_CLUSTER,
    GRAPH_ATTR,
    HOURLY_CLUSTER,
    NODE_ATTR,
    OUT_DIR,
    SUB_CLUSTER,
)
from diagrams import Cluster, Diagram, Edge
from diagrams.aws.analytics import Athena, KinesisDataFirehose, KinesisDataStreams
from diagrams.aws.compute import Fargate, Lambda
from diagrams.aws.cost import Budgets
from diagrams.aws.database import Dynamodb
from diagrams.aws.general import Users
from diagrams.aws.integration import SNS, SQS, Appsync, Eventbridge, EventbridgeRule, StepFunctions
from diagrams.aws.management import Cloudwatch
from diagrams.aws.ml import Bedrock
from diagrams.aws.network import CloudFront
from diagrams.aws.storage import S3
from diagrams.generic.database import SQL
from diagrams.programming.language import Python

TITLE = (
    "Matchday in the Cloud: a serverless learning model (eu-central-1)\n"
    "4,159 events per match from StatsBomb open data, pushed live to a public fan page "
    "(Phases 0-5), load-tested with synthetic tracking data (Phase 6)."
)

with Diagram(
    TITLE,
    filename=str(OUT_DIR / "architecture-matchday"),
    outformat="png",
    show=False,
    direction="LR",
    graph_attr=GRAPH_ATTR,
    node_attr=NODE_ATTR,
    edge_attr=EDGE_ATTR,
):
    with Cluster("Local machine", graph_attr=EXTERNAL_CLUSTER):
        statsbomb = SQL("StatsBomb open data\nevent JSON on GitHub")
        generator = Python("generator CLI\nconvert, upload,\ncloud-replay")

    with Cluster("Local machine", graph_attr=EXTERNAL_CLUSTER):
        tail = Python("make tail\nchecks order by seq")
    fans = Users("Fans in the browser\nscore, feed, xG race")

    with Cluster("AWS", graph_attr=AWS_CLUSTER):
        with Cluster("CoreStack: replay (no hourly cost)", graph_attr=SUB_CLUSTER):
            match_bucket = S3("Match bucket\nmatches/<id>.json")
            clock = StepFunctions("Match clock\npublish, wait 60/speed s")
            publisher = Lambda("Publisher\none match minute")

        with Cluster(
            "MatchdayStack: per session, $0.018 per hour, destroyed after use",
            graph_attr=HOURLY_CLUSTER,
        ):
            stream = KinesisDataStreams("Kinesis\n1 shard, key matchId")
            firehose = KinesisDataFirehose("Firehose\n60 s buffer, gzip")

        with Cluster("CoreStack: processing (no hourly cost)", graph_attr=SUB_CLUSTER):
            processor = Lambda("Processor\nenrich, xG, state, goals")
            dlq = SQS("DLQ\npointers to failed records")
            state = Dynamodb("Match state\nidempotent transactions")
            goals = Eventbridge("Default bus\nMatchGoal events")
            goal_log = Cloudwatch("Goal log group")
            goal_mail = SNS("Goal email")
            archive = S3("Raw archive\nraw/dt=YYYY-MM-DD/")
            athena = Athena("Glue table + Athena\nshots per team")

        with Cluster("CoreStack: live updates (no hourly cost)", graph_attr=SUB_CLUSTER):
            appsync = Appsync("AppSync Events\n/matches/{id}\nIAM publish, API key subscribe")
            catch_up = Lambda("Catch-up\nfunction URL, IAM auth")

        with Cluster("FanStack: public page (CloudFront Free plan)", graph_attr=SUB_CLUSTER):
            cdn = CloudFront("CloudFront + WAF\nrate limit, 2 s cache on /api")
            site = S3("Site bucket\nweb/ (OAC)")

        with Cluster("CoreStack: Phase 6 (no hourly cost)", graph_attr=SUB_CLUSTER):
            loadgen = Lambda("Load generator\nN matches x 25 frames/s\nthrottles counted")
            commentary = Lambda("Goal commentary\none sentence, written once")
            bedrock = Bedrock("Bedrock\nClaude Haiku 5.5")

        with Cluster(
            "LoadTestStack: load-test session only, ~$0.016 per hour",
            graph_attr=HOURLY_CLUSTER,
        ):
            consumer = Fargate("Fargate task (ECS)\nno NAT, state in memory")

        with Cluster("CoreStack: guardrails", graph_attr=SUB_CLUSTER):
            budget = Budgets("Budget\n$5 forecast, $15 actual")
            hourly = EventbridgeRule("Hourly rule")
            watchdog = Lambda("Stack watchdog")
            alerts = SNS("Email alerts")

    # Phases 0-4
    statsbomb >> Edge(label="download, convert", **BUILT) >> generator
    generator >> Edge(label="upload", **BUILT) >> match_bucket
    generator >> Edge(label="start execution", **BUILT) >> clock
    clock >> Edge(label="every match minute", **BUILT) >> publisher
    match_bucket >> Edge(label="read once", **BUILT) >> publisher
    publisher >> Edge(label="put_records", **BUILT) >> stream
    stream >> Edge(label="GetRecords", **BUILT) >> tail
    hourly >> Edge(**BUILT) >> watchdog >> Edge(label="MatchdayStack > 6 h", **BUILT) >> alerts
    budget >> Edge(**BUILT) >> alerts
    stream >> Edge(label="event source mapping\nbatches of 100, 1 s", **BUILT) >> processor
    processor >> Edge(label="key events", **BUILT) >> state
    processor >> Edge(label="PutEvents", **BUILT) >> goals
    goals >> Edge(**BUILT) >> goal_log
    goals >> Edge(**BUILT) >> goal_mail
    stream >> Edge(label="after 3 retries", **BUILT) >> dlq
    stream >> Edge(**BUILT) >> firehose >> Edge(**BUILT) >> archive >> Edge(**BUILT) >> athena

    # Phase 5: the fan page
    processor >> Edge(label="one message per batch\n(SigV4 POST)", **BUILT) >> appsync
    state >> Edge(label="state + key events", **BUILT) >> catch_up
    catch_up >> Edge(label="/api/* (OAC)", **BUILT) >> cdn
    site >> Edge(label="/ (OAC)", **BUILT) >> cdn
    appsync >> Edge(label="WebSocket push", **BUILT) >> fans
    cdn >> Edge(label="page, catch-up", **BUILT) >> fans

    # Phase 6: load test, Fargate comparison, goal commentary
    loadgen >> Edge(label="tracking frames\nput_records", **BUILT) >> stream
    stream >> Edge(label="GetRecords loop", **BUILT) >> consumer
    goals >> Edge(label="MatchGoal", **BUILT) >> commentary
    commentary >> Edge(label="one call per goal", **BUILT) >> bedrock
    commentary >> Edge(label="text once", **BUILT) >> state
    commentary >> Edge(label="commentary message", **BUILT) >> appsync
