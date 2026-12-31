# Phase 2 post notes: "The match clock is a state machine"

Raw material for the post. Nothing is published while building.

## Story beats

1. **The match needs a clock.** Locally, a Python loop sleeps until each event is due. In the cloud,
   who keeps time for 100 minutes? A Lambda can't (15 minutes, and it bills while it sleeps).
2. **Step Functions as a metronome.** *Publish minute → Final whistle? → Wait one match minute*, in a
   loop. The Wait state costs nothing while it waits; the whole match is about 300 state transitions.
3. **Speed is one number.** The wait is `60 / speed` seconds: 6 s at 10x, 1 s at 60x, 60 s for real
   time. Half-time is skipped, stoppage time is kept (same timeline as Phase 1).
4. **One shard, one key.** All events of a match use matchId as partition key, so they land on one
   shard in order... unless a retry reorders them. Why every event carries `seq`.
5. **Cost split, made visible.** Only one resource bills by the hour: the Kinesis shard, $0.018 an
   hour. So it got its own stack, deployed for the session and destroyed right after. Everything else
   is free while idle and stays deployed. (ADR 0003)

## Checklist

- [x] Screenshot: Step Functions graph mid-match (Publish minute and Wait one match minute states)
- [x] Screenshot: `make tail` output with a goal and the final summary
- [x] Screenshot: execution output with `publishedTotal: 4159`
- [x] Measured: wall-clock time of the 10x replay: 652.9 s (10.9 min) on 2026-12-31
- [x] Measured: put-to-stream lag p50 140 ms, p95 176 ms, max 191 ms
- [x] Measured: 294 states entered in one replay (Step Functions execution history, 884 history events)
- [ ] Cost of the session from Cost Explorer a day later (expected about $0.02)

## Result of the cloud replay (2026-12-31, execution `3895232-10x-20261231T080811`)

`make tail` received **4,159 events, in order, 0 duplicates, 0 unreadable**, final score
Bayer Leverkusen 3, Bayern Munich 0. The execution succeeded with `publishedTotal: 4159` after 98
publisher calls. The 10x replay took 10.9 minutes, not 9.8: each loop adds the Lambda call and the
state transitions (about 0.6 s per minute) on top of the 6 s wait.

## Numbers

| Item | Value |
|---|---|
| Events in Leverkusen 3-0 Bayern | 4,159 |
| Replay minutes (publisher calls) | 98 |
| Events per call (average) | 42 |
| Wait per minute at 10x | 6 s |
| States entered per replay | 294 measured (free tier: 4,000 transitions a month) |
| Wall-clock time at 10x | 652.9 s (10.9 min) |
| Put-to-stream lag (emittedAt to Kinesis arrival) | p50 140 ms, p95 176 ms, max 191 ms |
| Kinesis shard | $0.018 per hour in eu-central-1 |
| PUT payload units per match | 4,159 ($0.00007) |

## Screenshots

The match clock as a state machine (definition):

![Step Functions graph](step_functions_graph.png)

Mid-match, publishing a minute (blue = running) and waiting for the next one:

![Publish minute running](step_functions_execution_wait_state.png)
![Wait one match minute running](step_functions_execution_choice_state.png)

Full time: every state succeeded, and the final output shows 4,159 events in 98 minutes:

![Execution succeeded](step_functions_execution_successful.png)
![Execution output](step_functions_execution_output.png)

The consumer at the final whistle: Frimpong's 3-0 at 94:38, then the summary:

![Tail output](tail_output.png)

Kinesis incoming records (the limit line is 1,000 records per second per shard, summed over the period)
and the publisher's custom metric in CloudWatch:

![Kinesis monitoring](kinesis_monitoring.png)
![CloudWatch metrics](cloudwatch_logs_events_published.png)

## Lessons learned

- `grant_read` on an S3 bucket adds `s3:GetObject*`, `s3:GetBucket*` and `s3:List*`. With a "no wildcard
  actions" rule, an explicit `s3:GetObject` on `matches/*` is the honest least privilege.
- `auto_delete_objects=True` on a bucket adds a helper Lambda (with wildcard S3 rights, and not reached
  by the tag aspect). Not worth it for one small bucket that is emptied once at the end.
- A CDK asset with glob excludes needs `.*` too: `"*"` does not match dotfiles, and the first package
  picked up entries from `.git`, `.venv` and the tool caches. A test now checks that the publisher package holds only `services/`.
- The Wait state needs whole seconds, so the speed is limited to 1–60.
- `aws login` credentials need `boto3[crt]` in Python; the AWS CLI has it built in. The first
  `make upload` failed with `MissingDependencyException` (fixed in PR #3).
- A "10x" loop is slower than 10x: the Wait state plus the Lambda call and transitions. For an exact
  pace, the Lambda could return the remaining wait (60/speed minus its own run time).
