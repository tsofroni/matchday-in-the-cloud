# ADR 0003: The match clock, the publisher and the stream

- **Status:** accepted
- **Date:** 2026-12-30
- **Phase:** 2
- **Amends:** ADR 0001, decision 1 (the match clock moves from MatchdayStack to CoreStack)

## Context

Phase 2 replays a converted match (4,159 events, 97.7 minutes of play) into Kinesis at a speed factor,
for example 10x in about 10 minutes. Three parts are needed: a stream, something that keeps time, and
something that writes the events.

Their prices in eu-central-1 (AWS price list, December 2026):

| Part | Price | One session (1 h, one replay at 10x) |
|---|---|---|
| Kinesis, provisioned shard | $0.018 per shard-hour, **even when idle**; $0.0175 per million PUT payload units | ~$0.02 |
| Step Functions Standard | first 4,000 state transitions a month free, then $0.025 per 1,000 | ~300 transitions: free |
| Lambda | per request and GB-second; always-free tier 1M requests a month | 98 calls: free |
| S3 | per GB-month and request | 1 MB per match: free in practice |

Only the shard bills by the hour. The plan put everything in MatchdayStack, and ADR 0001 said that
"the match clock" belongs there too. But then the free parts could not be deployed and tested on their
own, and every session would wait for a Lambda and a state machine to be created and deleted.

## Decision

1. **MatchdayStack holds only the Kinesis stream.** The match bucket, the publisher Lambda and the
   Step Functions match clock live in CoreStack, because they cost nothing while idle. The publisher
   finds the stream by its fixed name (`matchday-events`); its IAM policy uses an ARN built from that
   name, not a CloudFormation export. So there is no cross-stack reference, and MatchdayStack can be
   destroyed at any time without touching CoreStack. A CDK test checks that MatchdayStack contains
   exactly one resource, the stream.
2. **The stream is provisioned, 1 shard, 24 h retention, AWS-managed key, deleted with the stack.**
   On-demand mode bills about $0.04 per stream-hour even with no traffic. 24 h is the minimum and is
   included in the shard price. The key `aws/kinesis` has no monthly fee. `DeletionPolicy: Delete` is
   set explicitly and tested: a retained stream would keep billing after `make matchday-down`.
3. **Step Functions Standard, not Express.** An Express workflow runs for at most 5 minutes; a replay
   at 10x runs for 10, at real time for 100. Standard bills per state transition. The loop is
   *publish → choice → wait*, 3 transitions per minute, about 300 per match, so 13 replays a month
   fit in the free tier.
4. **The state machine waits, the Lambda does not.** The match clock's Wait state costs nothing while it
   waits. A Lambda that sleeps between minutes would bill for every second of waiting and could not run
   longer than 15 minutes. The graph in the console also makes the clock visible, which suits the post.
5. **One call per replay minute.** Minutes count playing time from kick-off with the same timeline as the
   local replay (half-time skipped, stoppage time kept): 98 minutes for the default match. The publisher
   puts all events of one minute in one burst, about 43 records, well under the shard limit of 1,000
   records or 1 MB per second. The wait is `round(60 / speed)` whole seconds, because the Wait state
   needs an integer. The speed is therefore limited to 1–60 (6 s at 10x, 1 s at 60x).
6. **The Lambda returns the next loop input.** Input `{matchId, speed}`; output adds `minute`,
   `publishedTotal`, `totalMinutes`, `waitSeconds` and `done`. The Choice state ends the match on `done`.
   The final execution output shows how many events were published, so the "done when" check is
   readable in the console.
7. **`put_records` with matchId as partition key, retrying only the failed records.** Up to 5 attempts
   with exponential backoff, then the execution fails. A retried record arrives after records that were
   sent behind it, so the order can break under throttling. That is why every envelope carries `seq`,
   and why the consumer checks it. Strict order would need one `PutRecord` call per event with
   `SequenceNumberForOrdering`, which is about 40 times as many API calls.
8. **The publisher reads the match from S3 once per warm container** and keeps the minutes in memory. All
   98 calls of a replay usually hit the same container, so S3 is read once.
9. **The local consumer polls with GetRecords once a second** (`python -m generator tail`). It uses the
   shard's shared read throughput (5 calls and 2 MB per second), which needs no extra resource.
   Enhanced fan-out would push records with lower latency but bills per consumer-shard hour.

## Consequences

- `make core-up` now also creates the bucket, publisher and match clock. They can be deployed and
  tested at no cost, without the stream.
- `make replay` refuses to start when the stream does not exist, with a hint to run `make matchday-up`.
- If MatchdayStack is destroyed during a replay, the next publisher call fails and so does the
  execution. Nothing keeps running or billing.
- Phase 3 adds stream consumers (processor Lambda, Firehose). Whatever is bound to the stream
  (event source mapping, Firehose delivery stream) must be created and deleted together with it, in
  MatchdayStack; the processor function itself can stay in CoreStack. Done in ADR 0004.
- Destroying CoreStack at the end of the project needs an empty match bucket first (no auto-delete
  helper, which would add a Lambda with wildcard S3 permissions).
