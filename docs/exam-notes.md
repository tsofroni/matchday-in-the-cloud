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
because only about 150 key events per match go through it; passes only move the clock, once per
batch.
</details>
