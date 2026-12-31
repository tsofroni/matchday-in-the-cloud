"""Matchday in the Cloud: the serverless learning model, as built and as planned.

Solid lines: deployed and tested (Phases 0-3). Dashed lines and "(Phase n)": planned (docs/plan.md).
The orange cluster is MatchdayStack, the only part billed per hour; every other AWS cluster belongs
to CoreStack, drawn as several groups so the data flows left to right. Render with `make diagrams`.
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
    PLANNED,
    PLANNED_CLUSTER,
    SUB_CLUSTER,
)
from diagrams import Cluster, Diagram, Edge
from diagrams.aws.analytics import Athena, KinesisDataFirehose, KinesisDataStreams
from diagrams.aws.compute import Lambda
from diagrams.aws.cost import Budgets
from diagrams.aws.database import Dynamodb
from diagrams.aws.general import Users
from diagrams.aws.integration import SNS, SQS, Appsync, Eventbridge, EventbridgeRule, StepFunctions
from diagrams.aws.management import Cloudwatch
from diagrams.aws.network import CloudFront
from diagrams.aws.storage import S3
from diagrams.generic.database import SQL
from diagrams.programming.language import Python

TITLE = (
    "Matchday in the Cloud: a serverless learning model (eu-central-1)\n"
    "4,159 events per match from StatsBomb open data. Solid: built (Phases 0-3). "
    "Dashed: planned (Phases 4-5)."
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
    fans = Users("Fans in the browser\n(Phase 5)")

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
            processor = Lambda("Processor\nenrich, state, goals\n(xG in Phase 4)")
            dlq = SQS("DLQ\npointers to failed records")
            state = Dynamodb("Match state\nidempotent transactions")
            goals = Eventbridge("Default bus\nMatchGoal events")
            goal_log = Cloudwatch("Goal log group")
            goal_mail = SNS("Goal email")
            archive = S3("Raw archive\nraw/dt=YYYY-MM-DD/")
            athena = Athena("Glue table + Athena\nshots per team")

        with Cluster("CoreStack: fan page (planned)", graph_attr=PLANNED_CLUSTER):
            appsync = Appsync("AppSync Events\n/matches/{id} (Phase 5)")
            catch_up = Lambda("Catch-up URL\n(Phase 5)")
            cdn = CloudFront("CloudFront + WAF\nS3 fan page (Phase 5)")

        with Cluster("CoreStack: guardrails", graph_attr=SUB_CLUSTER):
            budget = Budgets("Budget\n$5 forecast, $15 actual")
            hourly = EventbridgeRule("Hourly rule")
            watchdog = Lambda("Stack watchdog")
            alerts = SNS("Email alerts")

    # Built: Phases 0-3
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

    # Planned: Phases 4-5
    processor >> Edge(label="publish", **PLANNED) >> appsync
    state >> Edge(label="current state", **PLANNED) >> catch_up >> Edge(**PLANNED) >> cdn
    appsync >> Edge(label="live push", **PLANNED) >> fans
    cdn >> Edge(label="page, late joiners", **PLANNED) >> fans
