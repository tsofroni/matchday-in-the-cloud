# Phase 3 post notes: "What happens to a goal in the first second"

Raw material for the post. Nothing is published while building.

## Story beats

1. **One event, end to end.** Follow Frimpong's goal at 94:38 (the 3rd goal of Leverkusen 3-0
   Bayern, seq 4156):
   1. the publisher puts it on the stream (`emittedAt` 09:46:34.153);
   2. the event source mapping collects it into a batch (at most 1 s);
   3. the processor enriches it, and DynamoDB commits it in one transaction (`processedAt`
      09:46:35.226, **+1,073 ms**);
   4. EventBridge receives MatchGoal (`publishedAt` 09:46:35.259, **+33 ms**) and routes it to a log
      group and an email.

   From the stream to EventBridge in **1,106 ms**, and most of that time is the 1 s batching window,
   which is a setting, not the work. The title promises a second, and we land just over it: an honest
   detail for the post, and a knob (`MaximumBatchingWindowInSeconds`) to talk about.
2. **At-least-once everywhere, exactly-once where it matters.** Kinesis, Lambda retries and the replay
   can all deliver an event twice. A conditional transaction makes the second delivery a no-op. Proof:
   two full replays (10x, then 60x), the same fingerprint `cb6e889c67be`. In the second replay, all 47
   key events were skipped as duplicates and no goal email went out: 3 emails in total, not 6.
3. **Not every event deserves a write.** Only 47 of 4,159 events change the score sheet; the rest only
   move the clock, once per batch (98 batches at 10x). That is about 300 write units per replay
   (47 transactions × 4, plus 98 clock updates and 3 goal flags) instead of 8,000+ for a write per
   event.
4. **The goal that must not get lost.** If the email or EventBridge fails after the commit, the
   `goalPublished` flag makes the retry send it again (the outbox idea, in one attribute).
5. **A poisoned record.** It reached the stream at the start of the 60x replay and, judging by the
   metrics, was alone in its batch.
   It failed 4 invocations (1 + 3 retries, Lambda `Errors` = 4) and was then skipped. The match went
   on: all 4,159 real events were still processed. The DLQ received a pointer (shard and sequence
   numbers), not the data; `make dlq` read the data back from the stream, which keeps it for 24 hours.
6. **The metric that said zero.** `RecordsFailed` showed 0 during the poison test. When every record
   in a batch fails, Powertools raises `BatchProcessingError` and the handler never reached the line
   that emits the metric. Fixed: it is now also counted on that path, with a test. Lesson: test the
   failure path of your observability too, and read the platform's own metric (`Errors`) next to
   yours.
7. **The archive is raw on purpose.** Firehose writes everything, duplicates included: after two replays
   every event is in S3 twice, and the poisoned record is there too. Athena dedupes at query time (`count(DISTINCT eventid)`) and still says
   14 and 9 shots. Partition projection avoids a crawler. The query scanned 379.56 KB, but Athena
   bills at least 10 MB: $0.00005.
8. **Where the real system differs.** Stateful containers keep state in memory; here the state lives in
   DynamoDB because Lambda forgets everything between batches. (docs/architecture.md)

## Checklist

- [x] Screenshot: goal email (hide the address): `goal_emails.png`
- [x] Screenshot: MatchGoal entry in `/aws/events/matchday-goals` with emittedAt / processedAt /
  publishedAt: `log_group_goal_event.png`
- [x] Screenshot: DynamoDB STATE item: `dynamodb_state_item.png`
- [x] Screenshot: `make state` after replay 1 and after replay 2 (same fingerprint): `make_state.png`,
  `make_state_with_poison.png`
- [x] Screenshot: `make dlq` output and the SQS message body in the console: `make_dlq.png`,
  `dlq_sqs_message.png`
- [x] Screenshot: Athena "Shots per team" result: `athena_shots_query.png`, `make_shots.png`
- [x] Screenshot: Lambda trigger (Kinesis) on `matchday-processor`: `lambda_processor_trigger.png`
- [x] Measured: emit-to-process lag (CloudWatch metric `EmitToProcessMs`, p50 / p95):
  `cloudwatch_metric_p50_10x.png`, `cloudwatch_metric_p95_10x.png`, `cloudwatch_metric_p50_60x.png`,
  `cloudwatch_metric_p95_60x.png`
- [x] Measured: emit-to-publish lag of one goal (from the goal log entry)
- [x] Measured: data scanned by the Athena query
- [ ] Cost of the session from Cost Explorer on 2 January (expected about $0.03; exclude the Credit
  charge type, otherwise it shows $0.00)

`records_failed_metric_sql_query.png` shows the metric that said zero (beat 6). Its "95" is a
`COUNT()` of data points, one per successful invocation, not a number of failed records.

## Results

Measured on 2027-01-01 (UTC). Replay 1 at 10x from about 09:35, replay 2 at 60x from 10:01:41 with the
poisoned record. The lag metric is the slowest event per batch, so its p50 is "the slowest event of a
typical batch".

| Item | Value |
|---|---|
| Final state (both replays) | Leverkusen 3-0 Bayern, full time 95:41; shots (on target) 14 (9) – 9 (1); cards 3/0 – 2/0; 47 key events, last seq 4159 |
| Fingerprint after replay 1 | `cb6e889c67be` |
| Fingerprint after replay 2 | `cb6e889c67be` (identical) |
| Processor, replay 1 (10x) | 98 invocations, 4,159 events, 0 duplicates, 3 goals published |
| Processor, replay 2 (60x) | 95 successful invocations + 4 failed (the poison), 4,159 events, 47 duplicates skipped, 0 goals published |
| Goal emails | 3 (replay 1); none in replay 2 |
| DLQ message | 1 message: `RetryAttemptsExhausted` after 4 invocations, 1 record; data read back from the stream: `{"matchId": "3895232", "hello": "I am not an event envelope"}` |
| Athena: shots per team | Bayer Leverkusen 14 shots / 3 goals, Bayern Munich 9 / 0; 379.56 KB scanned, 679 ms run time (70 ms queued), billed as 10 MB ≈ $0.00005 |
| EmitToProcessMs, 10x | p50 1,232 ms, p95 2,151 ms, p99 3,632 ms (min 181, max 3,810; 98 batches) |
| EmitToProcessMs, 60x | p50 1,184 ms, p95 2,061 ms, p99 3,009 ms (min 216, max 3,194; 95 batches) |
| Goal: emittedAt → publishedAt | 1,106 ms (→ processedAt 1,073 ms, → publishedAt +33 ms); 3rd goal, 94:38, replay 1 |
| Cost of the session | (Cost Explorer, 2 January) |

Observations:

- The lag is almost the same at 10x and 60x: it is set by the 1 s batching window and the poller,
  not by the load. Six times more events per second did not make anything slower.
- The whole-window percentiles above come from `aws cloudwatch get-metric-statistics` with one period
  over each replay. The screenshots show 5-minute periods, so their values differ slightly
  (10x: p50 1,318 ms / p95 2,208 ms in the busiest 5 minutes).
