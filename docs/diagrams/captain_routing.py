"""Captain, the AI assistant in the Bundesliga app: how a question is routed to a model.

Simplified for the episode 8 post. Only the routing step is drawn: a small model rates the
question, then a cheaper or a stronger model answers it. The Athena query, the video helper and
the Guardrails checks are left out. This is not an official diagram. Render with `make diagrams`.
"""

from _common import AWS_CLUSTER, BUILT, EDGE_ATTR, GRAPH_ATTR, NODE_ATTR, OUT_DIR
from diagrams import Cluster, Diagram, Edge
from diagrams.aws.general import MobileClient, User
from diagrams.aws.ml import Bedrock

TITLE = (
    "Captain in the Bundesliga app: which model answers? (simplified)\n"
    "A small model rates each question, then the cheapest model that can handle it answers."
)

with Diagram(
    TITLE,
    filename=str(OUT_DIR / "captain-routing"),
    outformat="png",
    show=False,
    direction="LR",
    graph_attr={**GRAPH_ATTR, "ranksep": "1.2"},
    node_attr=NODE_ATTR,
    edge_attr=EDGE_ATTR,
):
    question = User('Fan asks a question\n"How many headed goals\nthis season?"')
    answer = MobileClient("Answer in the app")

    with Cluster("Amazon Bedrock", graph_attr=AWS_CLUSTER):
        router = Bedrock("Amazon Nova 2 Lite\nsmall, fast model:\nhow hard is it?")
        nova_pro = Bedrock("Amazon Nova Pro\ncheaper model")
        sonnet = Bedrock("Claude Sonnet 4\nstronger model")

    question >> Edge(**BUILT) >> router
    router >> Edge(label="simple\n(about 45%)", **BUILT) >> nova_pro
    router >> Edge(label="harder", **BUILT) >> sonnet
    nova_pro >> Edge(**BUILT) >> answer
    sonnet >> Edge(**BUILT) >> answer
