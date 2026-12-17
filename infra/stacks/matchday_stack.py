"""MatchdayStack: everything that bills per hour, deployed only for a replay session.

Phase 0 leaves it empty on purpose. Phase 2 adds the 1-shard provisioned Kinesis stream,
the publisher Lambda and the Step Functions match clock. Run `make matchday-down` after
every session; the CoreStack watchdog emails you if this stack lives longer than 6 hours.
"""

from aws_cdk import Stack
from constructs import Construct

STACK_NAME = "MatchdayStack"


class MatchdayStack(Stack):
    def __init__(self, scope: Construct, construct_id: str, **kwargs) -> None:
        super().__init__(scope, construct_id, **kwargs)
