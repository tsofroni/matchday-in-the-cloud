# ADR 0007: Load test with synthetic tracking data, and a Fargate consumer to compare

- **Status:** accepted
- **Date:** 2027-01-02
- **Phase:** 6
- **Builds on:** ADR 0002 (event envelope), ADR 0003 (one provisioned shard, fixed names), ADR 0004
  (processor Lambda on an event source mapping)

## Context

Phase 6 must answer: **at what event rate does the 1-shard design break?** A replayed match is far too
small to find out. One match has about 3,400 events; even at 10x that is about 6 records a second. The
real feed is mostly positional tracking data: 22 players and the ball, 25 times a second.

What limits one shard (AWS documentation, provisioned mode):

| Side | Limit per shard | Shared by |
|---|---|---|
| Write | 1 MB/s **or** 1,000 records/s, whichever comes first | all producers |
| Read | 2 MB/s and 5 `GetRecords` calls/s | all shared-throughput consumers: today the processor's event source mapping and Firehose |

Constraints:

- **No Docker** on the machine that deploys, so no container image builds (`ContainerImage.from_asset`).
- **No NAT gateway.** It bills about $0.05 an hour plus data, more than everything else together.
- **The account allows 10 concurrent Lambda executions.** A parallelization factor of 10 on the mapping
  (the usual way to speed up a Lambda consumer on one shard) can't be tested.
- Everything billed per hour lives in a stack that is destroyed after the session (ADR 0001).

## Decision

### 1. One Kinesis record per tracking frame

`services/common/tracking.py` generates a deterministic match of tracking frames: 22 players drift
around 4-4-2 positions, the ball moves between players and is sometimes lofted. **Each frame is one
normal envelope** (ADR 0002 unchanged) with type `Tracking`:

- `location` is the ball `[x, y, z]`, `details` has `frame` and both teams as `[shirt, x, y]`;
- `matchId` is `load-01`, `load-02`… and is also the partition key, so every match lands on the one shard;
- one frame is **about 570 bytes** (measured, tested with an upper bound).

So **one match = 25 records/s ≈ 14 KB/s**. The record limit (1,000/s) is reached at **40 matches**,
long before the byte limit (1 MB/s would need about 70 matches). The test therefore measures the
record limit, the one the real feed hits too: tracking is many small records.

Batching several frames into one record would lift the record limit about 50-fold, but it changes
the contract for every consumer. That trade-off goes into the comparison document instead.

### 2. A load generator Lambda, invoked one step at a time

`matchday-loadgen` (CoreStack, free while idle, fixed name) takes `{matches, seconds}` for one step:

- sends `matches × 25` records a second in real time: 5 ticks a second, each with 5 frames per match;
- uses `PutRecords` with up to 500 records per call, in 4 threads;
- **counts throttled records instead of retrying them.** Offered vs accepted load *is* the measurement.
  A retrying producer hides the limit and just falls behind;
- returns offered, accepted and throttled records, KB/s, put latency p50/p95 and late ticks (a tick
  that started late means the Lambda, not Kinesis, was the limit).

`make load-test STEPS=1,5,10,20,30,40,50` runs the steps with a 20 s pause between them, so each step
is its own CloudWatch minute. Frames are built once from templates (about 220 µs each to generate
from scratch, too slow for 2,000 a second).

### 3. The processor skips tracking frames cheaply

The processor handles `Tracking` before it reads the match header from S3: it counts the frame,
measures the lag (`TrackingLagMs`, `TrackingFrames`) and returns. No S3, no DynamoDB, no live message.
Without this, every load-test frame would fail (no header for `load-01`) and land in the DLQ.

This makes the Lambda side a **pure consumer throughput test**: decode, validate, count. A real
tracking consumer would do more work per frame, so the measured Lambda limit is an upper bound.

`TrackingLagMs` is its own metric, so the replay latency (`EmitToProcessMs`, Phase 5) stays clean.

### 4. What "breaks" means

A step **breaks the design** when either is true:

1. **Write side:** accepted < offered, that is, the shard throttles (`WriteProvisionedThroughputExceeded`).
2. **Read side:** a consumer falls behind and does not catch up: its iterator age (Lambda) or
   `MillisBehindLatest` (Fargate) is **above 10 s at the end of the step and still growing**.

The break rate is the highest step that passes both, in records per second.

### 5. A small Fargate consumer, without Docker and without NAT

`LoadTestStack` (deployed only for the comparison, destroyed the same session):

- **Network:** a VPC with one public subnet in one AZ, **no NAT gateway**, and no inbound rule on the
  task's security group (egress 443 only). The task gets a public IP to reach the Kinesis and
  CloudWatch endpoints. `restrict_default_security_group=False`, because CDK would otherwise add a
  custom-resource Lambda to lock the unused default group.
- **Image without a build:** the public `public.ecr.aws/lambda/python:3.13` image already has boto3.
  The entry point becomes `python3 -c`, and the command is the text of
  `services/fargate_consumer/consumer.py`, read at synth time. No ECR repository, no Docker.
- **Task:** ARM64, 0.25 vCPU, 0.5 GB, desired count 1, minimum healthy 0 (two tasks never read at the
  same time).
- **Consumer:** a `GetRecords` loop from `LATEST`, at most 4 calls a second, up to 10,000 records
  per call. It **keeps state in memory**: distance covered per player per match, the kind of running
  state a Lambda loses between invocations. Every 10 s it sends `FramesConsumed`, `ConsumeLagMs`,
  `MillisBehindLatest` and `ReadThrottled` (namespace `Matchday`, `service=fargate-consumer`).
- **Permissions:** read on this one stream; `cloudwatch:PutMetricData` only with the condition
  `cloudwatch:namespace = Matchday`.
- **Cost:** 0.25 vCPU × $0.03725 + 0.5 GB × $0.00409 + one public IPv4 address at $0.005
  = **about $0.016 an hour** (eu-central-1 list prices, AWS Price List, December 2026).

For the Fargate run the Lambda consumer is paused (`make matchday-up PROCESSOR=off`), so both
consumers are measured alone against the same shard.

## Consequences

- The break rate is measured on **one consumer at a time plus Firehose**, the way the stack runs.
  Adding consumers would lower the read-side limit (5 calls/s shared); enhanced fan-out would lift it,
  at $0.018 per consumer-shard hour.
- The Lambda result is an upper bound for real work per frame (see 3).
- The load test writes up to a few hundred MB of frames into the Firehose archive. That is cents, and
  Athena queries filter by type, so the shot table is unaffected.
- `LoadTestStack` is the one new stack that bills by the hour. It must be destroyed the same session;
  `make loadtest-down` does that.
- The mapping settings `PROCESSOR`, `BATCH_SIZE` and `BATCH_WINDOW` are make variables with the old
  defaults, so a plain `make matchday-up` still deploys exactly the Phase 5 stack.

## Alternatives considered

- **Load from the laptop.** Measures the home upload link as much as Kinesis; rejected.
- **Retrying producer** (the publisher's behaviour from ADR 0003). Hides throttling as latency;
  rejected for the test.
- **Several frames per record.** Far more matches per shard, but a different contract; discussed in
  [serverless-vs-production.md](../serverless-vs-production.md).
- **Kinesis Client Library on Fargate.** Adds a DynamoDB lease table and a Java daemon for one shard;
  a plain `GetRecords` loop is enough to compare.
- **Managed Service for Apache Flink.** At least 1 KPU plus 1 KPU for the application ($0.132 each,
  about $0.26 an hour) and a JAR or Python packaging step. Priced on paper only.
