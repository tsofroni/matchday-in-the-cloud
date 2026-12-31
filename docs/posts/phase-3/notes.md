# Phase 3 post notes: "What happens to a goal in the first second"

Raw material for the post. Nothing is published while building.

## Story beats

1. **One event, end to end.** Follow the first goal of Leverkusen 3-0 Bayern:
   1. the publisher puts it on the stream (`emittedAt`);
   2. the event source mapping collects it into a batch (at most 1 s);
   3. the processor enriches it, and DynamoDB commits it in one transaction;
   4. EventBridge routes MatchGoal to a log group and an email (`processedAt`, `publishedAt`).

   The timestamps in the goal log entry are the post's numbers.
2. **At-least-once everywhere, exactly-once where it matters.** Kinesis, Lambda retries and the replay
   can all deliver an event twice. A conditional transaction makes the second delivery a no-op. Proof:
   two full replays, the same fingerprint.
3. **Not every event deserves a write.** About 150 of 4,159 events change the score sheet; the rest only
   move the clock, once per batch. That is about 1,000 write units per replay instead of 8,000+.
4. **The goal that must not get lost.** If the email or EventBridge fails after the commit, the
   `goalPublished` flag makes the retry send it again (the outbox idea, in one attribute).
5. **A poisoned record.** It fails, gets retried 3 times while the batch is split, and is then
   skipped. The match goes on. The DLQ receives a pointer, not the data: the data stays in the stream
   for 24 hours.
6. **The archive is raw on purpose.** Firehose writes everything, duplicates included. Athena dedupes at
   query time (`count(DISTINCT eventid)`), and partition projection avoids a crawler.
7. **Where the real system differs.** Stateful containers keep state in memory; here the state lives in
   DynamoDB because Lambda forgets everything between batches. (docs/architecture.md)

## Checklist

- [ ] Screenshot: goal email (hide the address)
- [ ] Screenshot: MatchGoal entry in `/aws/events/matchday-goals` with emittedAt / processedAt / publishedAt
- [ ] Screenshot: DynamoDB STATE item
- [ ] Screenshot: `make state` after replay 1 and after replay 2 (same fingerprint)
- [ ] Screenshot: `make dlq` output and the SQS message body in the console
- [ ] Screenshot: Athena "Shots per team" result
- [ ] Screenshot: Lambda trigger (Kinesis, batch size 100) on `matchday-processor`
- [ ] Measured: emit-to-process lag (CloudWatch metric `EmitToProcessMs`, p50 / p95)
- [ ] Measured: emit-to-publish lag of one goal (from the goal log entry)
- [ ] Measured: data scanned by the Athena query
- [ ] Cost of the session from Cost Explorer a day later (expected about $0.03)

## Results

(fill in after Part B of the setup guide)

| Item | Value |
|---|---|
| Fingerprint after replay 1 | |
| Fingerprint after replay 2 | |
| DLQ message | |
| Athena: shots per team | |
| EmitToProcessMs p50 / p95 | |
| Goal: emittedAt → publishedAt | |
