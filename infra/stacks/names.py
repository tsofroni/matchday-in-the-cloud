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

# Phase 5: the live fan page. AppSync Events and the catch-up Lambda live in CoreStack; FanStack
# (site bucket and CloudFront distribution) finds the catch-up function URL through SSM.
FAN_STACK_NAME = "FanStack"
EVENTS_API_NAME = "matchday-events-api"
CATCHUP_FUNCTION_NAME = "matchday-catchup"
CATCHUP_URL_DOMAIN_PARAM = "/matchday/catchup-url-domain"
FAN_SITE_BUCKET_PARAM = "/matchday/fan-site-bucket-name"
FAN_DISTRIBUTION_ID_PARAM = "/matchday/fan-distribution-id"
FAN_DOMAIN_PARAM = "/matchday/fan-domain"

# Phase 6: limits, costs and lessons. The load generator and the goal commentary live in CoreStack
# (free while idle); LoadTestStack (the Fargate consumer) is deployed only for the load test.
LOADTEST_STACK_NAME = "LoadTestStack"
LOADGEN_FUNCTION_NAME = "matchday-loadgen"
COMMENTARY_FUNCTION_NAME = "matchday-commentary"
FARGATE_CLUSTER_NAME = "matchday-loadtest"
FARGATE_SERVICE_NAME = "matchday-fargate-consumer"
