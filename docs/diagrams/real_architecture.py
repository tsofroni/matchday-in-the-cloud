"""Bundesliga Match Facts on AWS, simplified from public material.

Source: AWS for M&E Blog, "Behind the scenes: AWS real-time architecture for Bundesliga Match Facts"
(December 2023, co-authored by Sportec Solutions), figures 2 and 3 and the text. Only components
named there are drawn. This is not an official diagram. Render with `make diagrams`.
"""

from _common import (
    AWS_CLUSTER,
    EDGE_ATTR,
    EXTERNAL_CLUSTER,
    GRAPH_ATTR,
    NODE_ATTR,
    OUT_DIR,
    SUB_CLUSTER,
)
from diagrams import Cluster, Diagram, Edge
from diagrams.aws.analytics import ManagedStreamingForKafka
from diagrams.aws.compute import Fargate, Lambda
from diagrams.aws.database import Aurora, Dynamodb
from diagrams.aws.general import Users
from diagrams.aws.integration import EventbridgeScheduler
from diagrams.aws.ml import Sagemaker
from diagrams.aws.network import APIGateway
from diagrams.aws.storage import S3
from diagrams.generic.database import SQL
from diagrams.saas.logging import Datadog

TITLE = (
    "Bundesliga Match Facts on AWS (simplified, from the AWS for M&E blog, Dec 2023)\n"
    "3.6 million+ events per match: player and ball positions, curated events, metadata. "
    "15 Match Facts per match."
)

with Diagram(
    TITLE,
    filename=str(OUT_DIR / "architecture-real"),
    outformat="png",
    show=False,
    direction="LR",
    graph_attr=GRAPH_ATTR,
    node_attr=NODE_ATTR,
    edge_attr=EDGE_ATTR,
):
    with Cluster("Upstream data source (DFL / Sportec Solutions)", graph_attr=EXTERNAL_CLUSTER):
        feeds = SQL("Match feeds\nlive positions, curated events,\nmetadata, historical data")

    with Cluster("Back to the data source, then out", graph_attr=EXTERNAL_CLUSTER):
        fans = Users("Broadcasters, Bundesliga app\nand website (500M fans)")
    datadog = Datadog("Datadog\nlogs and tracing")

    with Cluster("AWS", graph_attr=AWS_CLUSTER):
        scheduler = EventbridgeScheduler("EventBridge Scheduler")
        game_check = Lambda("Lambda\nis a game running?")
        metadata_api = APIGateway("API Gateway\nHTTPS metadata pushes")
        feed_ingestion = Lambda("Lambda\nfeed ingestion")

        with Cluster("ECS on Fargate: ingress", graph_attr=SUB_CLUSTER):
            ingress = Fargate("DataIngress\nWebSocket client")
        with Cluster(
            "ECS on Fargate: 15 stateful BMF containers per match", graph_attr=SUB_CLUSTER
        ):
            bmfs = [
                Fargate("xGoals"),
                Fargate("Win Probability"),
                Fargate("... one per Match Fact"),
            ]

        msk = ManagedStreamingForKafka("Amazon MSK\ncentral event bus\n(Kafka topics)")
        models = Sagemaker("SageMaker endpoints\nML models")
        send_out = Lambda("Lambda SendOut")
        save_result = Lambda("Lambda SaveResult")
        aurora = Aurora("Aurora Serverless\nBI and quality dashboards")

        with Cluster("Storage", graph_attr=SUB_CLUSTER):
            archive = S3("S3\narchive, game simulation,\nad-hoc analysis")
            tables = Dynamodb("DynamoDB tables")

    scheduler >> game_check >> Edge(label="starts tasks") >> ingress
    feeds >> Edge(label="WebSocket, live data") >> ingress >> msk
    feeds >> Edge(label="HTTPS push") >> metadata_api >> feed_ingestion >> msk
    msk >> Edge(label="subscribe / publish", dir="both") >> bmfs
    bmfs >> Edge(label="inference") >> models
    msk >> send_out >> Edge(label="Match Facts via the data source") >> fans
    msk >> save_result >> aurora
    msk >> Edge(label="inputs and outputs") >> archive
    msk >> Edge(style="dotted") >> tables
    bmfs[-1] >> Edge(style="dotted", label="all logs") >> datadog
