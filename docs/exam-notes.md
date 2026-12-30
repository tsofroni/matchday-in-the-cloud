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
