"""Fixed resource names shared by both stacks.

The stacks find each other's resources by these names, never by a CloudFormation export, so
MatchdayStack can be created and destroyed at any time without touching CoreStack (ADR 0003).
Where a name must be globally unique (an S3 bucket), CoreStack writes it to an SSM parameter
instead, and MatchdayStack reads that parameter at deploy time (ADR 0004).
"""

# MatchdayStack: what bills per hour, plus what is bound to the stream.
MATCHDAY_STACK_NAME = "MatchdayStack"
STREAM_NAME = "matchday-events"
ARCHIVE_DELIVERY_STREAM_NAME = "matchday-archive"

# CoreStack: free while idle.
PROCESSOR_FUNCTION_NAME = "matchday-processor"
PROCESSOR_DLQ_NAME = "matchday-processor-dlq"
MATCH_STATE_TABLE_NAME = "matchday-match-state"
ARCHIVE_BUCKET_PARAM = "/matchday/archive-bucket-name"
ARCHIVE_RAW_PREFIX = "raw/"
ARCHIVE_ERROR_PREFIX = "errors/"
