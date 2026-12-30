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

- [ ] Screenshot: Step Functions graph mid-match (`graph_mid_match.png`)
- [ ] Screenshot: `make tail` output with a goal and the final summary
- [ ] Screenshot: execution output with `publishedTotal: 4159`
- [ ] Measured: wall-clock time of the 10x replay (expected about 10 minutes)
- [ ] Measured: put-to-stream lag p50 / p95 from the tail summary
- [ ] Measured: Step Functions state transitions for one replay (console: execution → events)
- [ ] Cost of the session from Cost Explorer a day later (expected about $0.02)

## Numbers (from the design, to be confirmed by the replay)

| Item | Value |
|---|---|
| Events in Leverkusen 3-0 Bayern | 4,159 |
| Replay minutes (publisher calls) | 98 |
| Events per call (average) | 42 |
| Wait per minute at 10x | 6 s |
| State transitions per replay | ~300 (free tier: 4,000 a month) |
| Kinesis shard | $0.018 per hour in eu-central-1 |
| PUT payload units per match | 4,159 ($0.00007) |

## Lessons learned

- `grant_read` on an S3 bucket adds `s3:GetObject*`, `s3:GetBucket*` and `s3:List*`. With a "no wildcard
  actions" rule, an explicit `s3:GetObject` on `matches/*` is the honest least privilege.
- `auto_delete_objects=True` on a bucket adds a helper Lambda (with wildcard S3 rights, and not reached
  by the tag aspect). Not worth it for one small bucket that is emptied once at the end.
- A CDK asset with glob excludes needs `.*` too: `"*"` does not match dotfiles, and the first package
  picked up entries from `.git`, `.venv` and the tool caches. A test now checks that the publisher package holds only `services/`.
- The Wait state needs whole seconds, so the speed is limited to 1–60.
