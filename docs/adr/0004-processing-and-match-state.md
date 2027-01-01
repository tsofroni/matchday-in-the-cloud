# ADR 0004: Processing, match state and the archive

- **Status:** accepted
- **Date:** 2026-12-31
- **Phase:** 3
- **Builds on:** ADR 0003 (only what bills by the hour, or is bound to the stream, lives in MatchdayStack)

## Context

Phase 3 adds the first consumers of the stream `matchday-events`:

- a processor that keeps the live match state (score, shots, cards, clock, last events) and announces
  every goal;
- an archive of every record that Athena can query.

Phase 3 is done when three checks pass:

- replaying the same match twice gives the same final state;
- a poisoned record lands in a DLQ without stopping the stream;
- Athena returns shots per team.

Prices in eu-central-1 (AWS price list, December 2026):

| Part | Price | One replay |
|---|---|---|
| Lambda event source mapping (Kinesis, standard polling) | free; the invocations bill as usual | ~200 invocations: free tier |
| DynamoDB on-demand | per request unit; storage per GB-month | ~300 write units per replay (measured: 47 key events): < $0.001 |
| EventBridge custom events | $1 per million | 3 goals: $0.000003 |
| SNS email | first 1,000 a month free | 3 emails: free |
| Firehose, Kinesis stream as source | $0.033 per GB, no hourly fee | ~1 MB: < $0.001 |
| Athena | $5 per TB scanned, at least 10 MB per query | $0.00005 per query |
| Glue Data Catalog | first million objects free | 1 database, 1 table: free |

Nothing here bills by the hour. The shard stays the only hourly cost.

## Decision

1. **The event source mapping and Firehose live in MatchdayStack, everything else in CoreStack.**
   - Both consumers are bound to the stream and cannot exist without it, so they are created and
     deleted with it.
   - The processor function, the table, the DLQ, the goal rule, the archive bucket, the Glue table and
     the Athena workgroup cost nothing while idle, so they stay in CoreStack.
   - MatchdayStack finds the function and the DLQ by their fixed names (`infra/stacks/names.py`).
   - It finds the archive bucket through the SSM parameter `/matchday/archive-bucket-name`, which it
     reads at deploy time. A bucket name has to be unique worldwide, so it is not fixed. The parameter
     is not a CloudFormation export, so either stack can still change without blocking the other.
   - A CDK test checks that MatchdayStack contains no `Fn::ImportValue` and keeps nothing after
     destroy.
2. **The event source mapping uses the settings from the plan:**
   - batch size 100 and a 1 s batching window;
   - starting position `TRIM_HORIZON`: the stream is new for every session, so nothing is missed if
     the replay starts before the mapping is enabled;
   - parallelization factor 1, so one batch per shard at a time keeps the order of a match;
   - `ReportBatchItemFailures`, bisect on error, at most 3 retries, and the SQS queue
     `matchday-processor-dlq` as on-failure destination.
3. **Idempotency comes from conditional DynamoDB transactions, not from the Powertools idempotency
   utility.**
   - Each key event (shots, goals, cards, substitutions, line-ups, half start and end; 47 in the
     Leverkusen match) is applied in one `TransactWriteItems` call with two actions:
     - a `Put` of the event item `EVENT#<seq:06d>#<eventId>`, conditioned on `attribute_not_exists(pk)`;
     - an `Update` of the counters in the `STATE` item.
   - If the event was applied before, the condition fails and the whole transaction is cancelled, so
     a retried batch or a second replay changes nothing. A plain conditional put followed by a separate
     update would lose the update if the function failed between the two.
   - Powertools idempotency would make two writes per record for all 4,159 records and store each
     response. It would also hide the mechanism the post wants to explain.
4. **The other ~4,000 events are not written one by one.**
   - Passes, carries and the rest change only the match clock.
   - Once per batch the clock moves to the batch's highest `seq`, under the condition
     `lastSeq < :seq`. So it never moves backwards and a replay does not move it at all.
   - "The last 20 events" is a descending query on the event items, so no list in the state item
     needs trimming.
5. **Goals are announced at least once, with an outbox-style flag.**
   - After a goal's transaction, the processor puts a `MatchGoal` event (source `matchday.processor`)
     on the default bus, then sets `goalPublished` on the event item.
   - If PutEvents fails, the record fails and is retried. The retry finds the goal already stored but
     not yet announced, and sends it again.
   - Consumers dedupe by `eventId`.
   - The score in the event is counted from the stored goal events up to that `seq`, so a goal that is
     sent again still reports the same score.
   - A rule sends `MatchGoal` events to a log group (for timings) and to an SNS email. The log group's
     resource policy is a plain `AWS::Logs::ResourcePolicy`: CDK's log-group target would add a
     custom-resource Lambda for it.
6. **What happens to a poisoned record:**
   1. A record that is not an envelope makes the record handler raise. Powertools reports it in
      `batchItemFailures` and still applies the other records of the batch.
   2. Lambda retries from the failed record, splitting the batch in half each time, at most 3 times.
   3. Lambda then sends the on-failure destination a pointer to the record: shard ID and first and last
      sequence number, not the data itself. The data stays in the stream for 24 hours;
      `python -m generator dlq` reads it back.
   4. The shard moves on: the match keeps playing.
7. **The archive is JSON Lines, gzipped, in one folder per day.**
   - Firehose writes to `raw/dt=YYYY-MM-DD/` with a 60 s or 5 MB buffer.
   - Firehose adds nothing between records, so the publisher now ends each record with a newline.
     `json.loads` ignores it, so no consumer changes.
   - The sources disagree on whether Firehose's `AppendDelimiterToRecord` processor works without
     dynamic partitioning, and dynamic partitioning bills extra.
   - Parquet conversion was rejected: it bills $0.02 per GB, needs a schema in Firehose, and the
     archive is about 1 MB per match.
8. **Athena uses partition projection, not a crawler.**
   - The Glue table computes the `dt` partitions from a date range, so there is no Glue crawler
     (billed per DPU-hour) and no `MSCK REPAIR`.
   - The OpenX JSON SerDe ignores malformed lines, so the poisoned record becomes a row of nulls
     instead of failing the query.
   - The workgroup `matchday` enforces its settings, cancels any query that would scan more than
     100 MB, and keeps results in `athena-results/` for 30 days.
   - The named query "Shots per team" counts `DISTINCT eventid`: the archive is raw and at-least-once
     (a match replayed twice is archived twice), so the dedupe happens in the query.

## Consequences

- `make core-up` creates the Phase 3 resources at no cost. MatchdayStack needs that CoreStack update
  first: the event source mapping needs the function, and Firehose needs the SSM parameter.
- `make matchday-down` deletes the mapping and Firehose with the stream. Records still in Firehose's
  60 s buffer are lost, so wait a minute after the last replay before tearing down.
- The processor needs the match file in the match bucket to tell home from away. A record of an
  unknown match fails and ends in the DLQ, like a poisoned one.
- The state table keeps about 50 small items per match (47 events plus STATE) and grows only with new matches.
  `make reset-state` deletes one match for a fresh demo.
- Destroying CoreStack at the end of the project needs the archive bucket emptied first, like the
  match bucket.
- Phase 4 adds xG to the enriched shot and to the counters. Phase 5 reads the state item and the last
  events for late joiners.
