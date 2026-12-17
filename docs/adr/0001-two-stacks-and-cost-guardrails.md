# ADR 0001: Two stacks and cost guardrails

- **Status:** accepted
- **Date:** 2026-12-17
- **Phase:** 0

## Context

The pipeline needs a streaming bus (Kinesis Data Streams). Kinesis bills per shard-hour whether or not
data flows: $0.015/hour for one provisioned shard (~$11/month), and $0.040 per stream-hour in on-demand
mode (~$29/month) even when idle. The rest of the design (Lambda, DynamoDB on-demand, Step Functions, S3,
AppSync Events) bills per request and costs close to nothing when nobody is watching a replay. The project
runs on about $150 of credits that expire around April 2027, and the target is under $5/month idle.

## Decision

1. **Two CDK stacks.** `CoreStack` is always on and may only contain resources billed per request or per GB.
   `MatchdayStack` holds everything billed per hour (from Phase 2: the 1-shard provisioned Kinesis stream,
   the match clock) and is deployed for a replay session and destroyed right after
   (`make matchday-up` / `make matchday-down`). A CDK assertions test fails if Kinesis, NAT gateways,
   VPCs or SageMaker endpoints appear in CoreStack.
2. **Budget alerts in code.** A monthly COST budget in CoreStack emails at $5 forecasted and $15 actual
   spend. Credits and refunds are **excluded**, otherwise the credits would hide real spend and no alert
   would ever fire while they last. Thresholds and email come from CDK context, not from the code.
3. **Stack watchdog.** An hourly Lambda in CoreStack checks how long MatchdayStack has existed and emails
   via SNS if it is older than 6 hours. Forgetting the teardown is the most likely way to overspend.
4. **One cost allocation tag.** `project=matchday` is applied once on the CDK app (`Tags.of(app)`), plus
   explicitly on the budget, which the tag aspect does not reach.

## Consequences

- A replay session starts with a `cdk deploy` of MatchdayStack (a minute or two) – acceptable for a
  learning project, unacceptable for a real 24/7 broadcaster.
- Anything that must survive between sessions (match state, fan page, AppSync API) belongs in CoreStack, so
  the boundary has to be checked for each new resource.
- Watchdog permissions are minimal: `cloudformation:DescribeStacks` on the MatchdayStack ARN only, and
  `sns:Publish` on its own topic via a CDK grant.
- The watchdog does not use reserved concurrency: new accounts can have an account concurrency limit of 10,
  and CloudFormation refuses reservations that would leave fewer than 10 unreserved. Reserved concurrency is
  saved for the public-facing Lambdas in Phase 5.

## Alternatives considered

- **Kinesis on-demand:** no capacity planning, but ~$29/month idle. Rejected.
- **SQS FIFO instead of Kinesis:** cheaper idle, but no replay and a weaker streaming story. Rejected.
- **One stack with a `deployStream` flag:** fewer stacks, but a mistake in the flag leaves the shard running,
  and a separate stack makes "is anything billable running?" a one-line check.
