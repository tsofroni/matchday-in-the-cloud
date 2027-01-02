# Exam notes

Two exam-style "why" questions per session about the decisions just made. Raw material for posts and
SAA-C03-style revision.

## Phase 0 – Setup and guardrails (2026-12-17)

**Q1. The project needs a Kinesis data stream that is used only a few hours a week. Which option keeps the
idle cost lowest while keeping the rest of the infrastructure always available?**

- A. Kinesis on-demand mode in the main stack
- B. One provisioned shard in the main stack
- C. One provisioned shard in a separate stack that is deployed per session and deleted afterwards
- D. Replace Kinesis with an always-on Amazon MSK cluster

<details><summary>Answer</summary>

**C.** Kinesis bills per shard-hour (provisioned) or per stream-hour (on-demand) even with no traffic. On-demand
idles at about $29/month, one provisioned shard at about $11/month. Putting the stream in its own stack and
deleting it after each session reduces the idle cost to zero. MSK is billed per broker-hour and costs far more.
</details>

**Q2. An account has $150 in promotional credits. An AWS Budgets cost budget with an actual-spend alert at
$15 never sends an email, although the services used would cost more than $15 a month. What is the most
likely cause, and how is it fixed?**

<details><summary>Answer</summary>

The budget includes credits in its cost types, so the net spend stays at $0 while the credits last. Set the
budget's cost types to exclude credits (and refunds) (`IncludeCredit: false`) so it tracks gross usage.
Budgets without actions are free, and a FORECASTED alert gives an early warning before the actual threshold.
</details>

## Phase 1 – Generator and event format (2026-12-30)

**Q1. Match events are written to a Kinesis data stream. Consumers must see the events of each match in
order, and several matches may run at the same time. Which partition key meets both needs?**

- A. `eventId`, so records spread evenly over all shards
- B. `matchId`
- C. A random UUID per record
- D. The event type (`Pass`, `Shot`, ...)

<details><summary>Answer</summary>

**B.** Kinesis guarantees order only within a shard, and all records with the same partition key go to the
same shard. With `matchId`, all events of one match stay in order on one shard, while different matches
can spread over several shards. `eventId` or a random UUID spreads the records of one match over all
shards and loses the order. The event type puts unrelated matches on the same key and splits each match
across keys.
</details>

**Q2. Every event carries both a match clock (`63:17`) and an `emittedAt` timestamp. Why keep both
instead of deriving one from the other?**

<details><summary>Answer</summary>

They measure different things. The match clock is when the event happened in the match, and it stays the
same in every replay at any speed. `emittedAt` is the wall-clock time when the publisher sent the event. The
fan page subtracts `emittedAt` from its own receive time to measure end-to-end latency (the CloudWatch
metric in Phase 5). `emittedAt` is stamped at emit time, never stored in the converted match, so the same
file can be replayed many times.
</details>

## Phase 2 – Ingestion and the match clock (2026-12-30)

**Q1. A workflow must call a Lambda function once per match minute and wait 6 to 60 seconds between
calls. A replay takes 10 to 100 minutes. Which design costs the least and stays within service limits?**

- A. One Lambda function that loops and sleeps between minutes
- B. A Step Functions Express workflow with a Wait state
- C. A Step Functions Standard workflow with a Wait state
- D. An EventBridge Scheduler schedule that fires every 6 seconds

<details><summary>Answer</summary>

**C.** A Standard workflow can run for up to a year and bills per state transition, not per second, so
waiting is free: about 300 transitions per match, inside the free tier of 4,000 a month. A Lambda that
sleeps bills for every second of waiting and stops after 15 minutes. An Express workflow runs for at most
5 minutes. EventBridge Scheduler's finest rate is one minute, and it knows nothing about the match or
the final whistle.
</details>

**Q2. A producer writes events with `PutRecords` to a 1-shard Kinesis stream, all with the same partition
key. Under throttling, some records in a batch fail and are retried. What happens to the order, and how
does this project handle it?**

<details><summary>Answer</summary>

`PutRecords` does not guarantee order: a single record failing does not stop the others in the batch.
A failed record that is retried lands after records that were sent behind it. Strict order needs
`PutRecord` per event with `SequenceNumberForOrdering`, which means many more API calls. This project
keeps `PutRecords` (one call per match minute), retries only the failed records, and puts a `seq`
number in every envelope. The consumer checks `seq` and reports out-of-order records, and the Phase 3
processor will sort or ignore by it.
</details>

## Phase 3 – Processing and match state (2026-12-31)

**Q1. A Lambda function reads a Kinesis stream through an event source mapping with an SQS on-failure
destination. After the retries are used up for a record, what arrives in the SQS queue?**

- A. The failed record's data, base64-encoded
- B. The whole batch, including the records that succeeded
- C. Metadata only: the shard ID and the first and last sequence number of the failed batch
- D. Nothing; Kinesis keeps the record and retries it until it expires

<details><summary>Answer</summary>

**C.** For stream sources (Kinesis, DynamoDB Streams), the on-failure destination receives a pointer
to the failed batch, not its data. The data stays in the stream and can be read back with
`GetShardIterator` (`AT_SEQUENCE_NUMBER`) only while the stream keeps it: 24 hours here. So a DLQ for a
stream is a to-do list, not a backup. Unlike for SQS sources, the record is not moved: the shard
skips past it so that later records are not blocked.
</details>

**Q2. The processor must count each goal once, even when a batch is retried or the match is replayed.
Why does it use `TransactWriteItems` (a conditional `Put` of an event item plus an `Update` of the
counters) instead of a conditional `PutItem` followed by a separate `UpdateItem`?**

<details><summary>Answer</summary>

With two separate calls, the function can fail between them. The marker exists but the counter was
never increased, and the retry sees the marker and skips the event, so the goal is lost. In a
transaction, both writes happen or neither does: if the condition `attribute_not_exists(pk)` fails
(a duplicate), the counter update is cancelled too. That gives exactly-once state on top of
at-least-once delivery. The price is twice the write units for those items. That is acceptable
because only 47 key events per match go through it; passes only move the clock, once per
batch.
</details>

## Phase 4 – The xG model (2027-01-01)

**Q1. A team has a small logistic-regression model (seven coefficients) that scores about 25 events
per hour, in bursts. Latency must stay under 100 ms, and the model should cost nothing while no match
is being played. Which option meets these requirements at the lowest cost?**

- A. A SageMaker real-time endpoint on the smallest instance type
- B. SageMaker Serverless Inference, called from the Lambda function that processes the events
- C. The coefficients shipped with the Lambda function that processes the events, scored in code
- D. A SageMaker batch transform job that runs once per match

<details><summary>Answer</summary>

**C.** Seven coefficients are a dot product and a sigmoid: microseconds of work inside an invocation
that already runs. A (real-time endpoint) bills for every hour its instance runs, even idle. B has
no idle cost, but it adds a network call per event and cold starts of several seconds after idle time,
which breaks the latency goal. D is not real time. SageMaker earns its place with large models, GPUs,
managed A/B tests or frequent retraining, not for a model that fits in a JSON file.
</details>

**Q2. A model is trained on shots from many matches and evaluated on a random 20% of the shots. The
test score looks better than it turns out in production. What is the most likely cause, and the fix?**

<details><summary>Answer</summary>

Leakage through correlated rows: shots from the same match share teams, goalkeepers and game state,
so a random split puts near-duplicates on both sides. Split by **group** (here by match), so that every
shot of a test match is unseen, and hold out the data the model will actually serve (here, the
replayed season). The same idea applies to any data with users, sessions or devices: split by the
entity, not the row.
</details>

## Phase 5 – Public fan page (2027-01-01)

**Q1. A static website is served from a private S3 bucket through CloudFront. It also has an API on a
Lambda function URL that only the website should call. Which setup keeps both origins private with
the least code?**

- A. Make the bucket public, put a secret header on CloudFront and check it in the Lambda code
- B. Origin access identity (OAI) for both the bucket and the function URL
- C. Origin access control (OAC) for both: a bucket policy that allows CloudFront for this
  distribution, and a function URL with AuthType AWS_IAM plus a resource policy for the distribution
- D. Put the Lambda function in a VPC and the bucket behind a VPC endpoint

<details><summary>Answer</summary>

**C.** OAC signs each origin request with SigV4. The bucket policy and the Lambda resource policy allow
only `cloudfront.amazonaws.com` with `AWS:SourceArn` set to this distribution, so the origins reject
everything that doesn't come through it (and through its WAF). OAI is the legacy mechanism: S3 only,
and it doesn't support Lambda function URLs or SSE-KMS (and the CloudFront flat-rate plans don't
allow it). A secret header (A) works, but it is a shared secret in code, and the bucket is public. D
adds per-hour VPC costs and doesn't solve the CloudFront side.
</details>

**Q2. A public web page receives live updates from AWS AppSync Events. Browsers need a credential to
subscribe, and only a backend Lambda function may publish. How should the channel namespace be
configured?**

- A. API key for publish and subscribe; keep the key out of the page's source code
- B. API key for subscribe only, IAM for publish only, the key short-lived; the Lambda role gets
  `appsync:EventPublish` on that namespace
- C. IAM for both; give every browser temporary credentials from an IAM user
- D. No authorization on subscribe, Cognito user pools for publish

<details><summary>Answer</summary>

**B.** Whatever a browser uses is public, however it is delivered, so the API key may only allow what
everybody may do: subscribe. Publishing needs IAM, a signed request from the processor's role, scoped
by the grant to one namespace. A short expiry limits the value of a copied key (here 7 days, renewed
on every deploy). A leaks publish rights to anyone who opens the developer tools. C would put long-term
IAM credentials in the page. AppSync Events has no "no authorization" mode (D), and Cognito user pools
mean a sign-in, which a public page doesn't want.
</details>

## Phase 6 – Limits, costs and lessons (2027-01-02)

**Q1. A Kinesis data stream with one provisioned shard receives 800 records per second of about 600
bytes each. Two applications read it with the standard `GetRecords` API, and a third team wants to add
its own consumer. Soon all consumers report `ReadProvisionedThroughputExceededException`, while
writes succeed. What is the most likely cause, and the fix with the least change?**

- A. The 1 MB/s write limit is exceeded; add a second shard
- B. Consumers share the shard's 5 `GetRecords` calls per second and 2 MB/s; register the consumers
  for enhanced fan-out
- C. The records are too large; compress them before `PutRecord`
- D. The stream's retention is too short; increase it to 7 days

<details><summary>Answer</summary>

**B.** 800 records/s × 600 bytes is 480 KB/s: inside both write limits (1,000 records/s, 1 MB/s),
which is why writes succeed. Reads are limited per shard to 5 `GetRecords` calls a second and 2 MB/s,
**shared by every standard consumer**. Each consumer polls about once a second, so the third one
pushes the shard over 5 calls. Enhanced fan-out gives each registered consumer its own 2 MB/s over a
push connection (`SubscribeToShard`), at an hourly price per consumer-shard. A second shard (A) would
also help, but only by splitting the calls, and it bills all the time. C and D don't touch read limits.
</details>

**Q2. A team processes 25 position updates per second per player from a Kinesis stream and needs each
player's running distance and speed over the last 10 seconds, with results in under a second. The
current Lambda consumer stores the last position per player in DynamoDB and is falling behind. Which
change fits best?**

- A. Raise the Lambda memory to 10 GB and the batch size to 10,000
- B. Replace DynamoDB with S3 for the per-player state
- C. Move the processing to Amazon Managed Service for Apache Flink (or a long-running consumer on
  ECS/Fargate) that keeps the per-player state in memory with checkpoints
- D. Put an SQS queue between Kinesis and Lambda

<details><summary>Answer</summary>

**C.** The workload is stateful and high-frequency: every record needs the previous state of its
player, and windows over time. Lambda keeps nothing between invocations, so each batch pays a database
round trip for state, and on one shard only one batch runs at a time (parallelization factor up to 10,
and concurrency quotas apply). Flink keeps keyed state in memory, checkpoints it, and has windows built
in; a Fargate consumer can do the same for simple logic. Bigger batches (A) raise latency and keep the
state problem. S3 (B) is slower than DynamoDB for this. SQS (D) loses the per-shard ordering the
distance calculation needs.
</details>
