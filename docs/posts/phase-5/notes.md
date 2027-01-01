# Phase 5 post notes: "From pitch to phone"

Raw material for the post. Nothing is published while building. The working title was "From pitch to
phone in under a second". The measured p50 is 1.2 s and p95 is 2.1 s, so the title becomes **"From pitch
to phone in about two seconds, and where the time goes"**. Publishing adds almost nothing; the time is
spent before the processor even runs (see Observations).

## Story beats

1. **The last hop.** Everything so far ended in DynamoDB and an email. Now the match goes to anyone with
   a browser: score, event feed and an xG race chart, pushed live while the replay runs.
2. **One message per batch.** After each batch, the processor sends the full state plus the batch's new
   key events to `/matches/{matchId}` on AppSync Events. That's about 100 messages per match at 10x, one
   signed HTTP POST each. AppSync fans each one out to every open browser.
3. **The late joiner.** A browser opening at minute 60 can't replay the stream. It asks the catch-up
   endpoint (a Lambda behind CloudFront) for the state and every key event so far, then subscribes. The
   same merge rules (events by eventId, state by lastSeq) make duplicates and reconnects harmless.
4. **Losing a message on purpose.** A failed live message doesn't stop the stream. The next message
   carries the full state anyway, and the page notices a gap (`keyEvents` higher than what it holds)
   and heals itself from catch-up. DynamoDB stays the truth; the WebSocket is a fast copy.
5. **Public, and $0.**
   - CloudFront's flat-rate Free plan includes WAF with an IP rate limit.
   - The catch-up answer is cached for 2 seconds at the edge, so a crowd costs a handful of Lambda
     calls, not one per viewer.
   - The AppSync key can subscribe but never publish, and it expires a week after each deploy.
   - The account allows only 10 concurrent Lambdas, so reserved concurrency wasn't an option; the
     cache and the rate limit do that job.
6. **The number.** `EmitToPublishMs`: from the moment the publisher put an event on the stream to the
   moment the page's message left the processor. p50 / p95 / p99 from CloudWatch, plus what the page
   itself showed ("pitch → this screen").
7. **What the real system does differently.** Bundesliga Match Facts sends results back to the league's
   data source, which distributes them to broadcasters and the app. Here the results go straight to the
   fans (docs/architecture.md).

## Checklist

- [x] Screen recording: two browsers side by side during the replay, plus a third browser joining late
  (`two_browsers_parallel.mp4`, local only: 304 MB is over GitHub's 100 MB file limit, so it is
  git-ignored and goes into the post directly)
- [x] Late join: shown live in the recording; the third browser showed the current score and xG at once
- [x] Screenshot: both browsers at full time, same state (`fanpage_two_browsers_full_time.png`)
- [x] Measured: `make latency MINUTES=30` right after the replay (`latency.png`)
- [ ] Optional: CloudWatch → Metrics → Matchday → service → `EmitToPublishMs`, p95 (same numbers as
  `latency.png`)
- [x] Measured: the page's "pitch → this screen" median over the replay (in the full-time screenshot)
- [x] Publish failures: 0 (101 `EmitToPublishMs` samples for 101 batches; it is only emitted when the
  publish succeeds)
- [ ] Optional: CloudFront → the distribution → Security: the Free plan and the rate-limit rule
- [ ] Measured: cost of the session (Cost Explorer, the day after, Credit excluded)

## Results

| Item | Value |
|---|---|
| Replay | match 3895232, 10x, 2027-01-01, two browsers plus one late joiner |
| EmitToProcessMs p50 / p95 / p99 / max | 1,229 / 2,086 / 2,253 / 4,318 ms (101 batches) |
| EmitToPublishMs p50 / p95 / p99 / max | 1,229 / 2,147 / 2,253 / 4,378 ms (101 batches) |
| Page "pitch → this screen", median | 2.34 s over 33 updates (last one 2.56 s; browser clock, approximate) |
| Live messages published / failed | 101 / 0 |
| Late join: score and xG shown | yes, at once (recording) |
| Final state on both browsers | 3:0, xG 1.01 – 0.87, shots 14 (9) – 9 (1), cards 3 – 2 |
| Session cost | pending |

## Observations

- Built locally first: `make web-demo` plays the processor's real messages for the test fixture
  (`web/demo.json`), so the page was built and checked without AWS.
- First cloud check (Part A): the page showed "Live" and the stored 3:0 from the Phase 4 replay
  right away. So the AppSync subscribe with the API key and the catch-up path (CloudFront → OAC →
  function URL → DynamoDB) both worked on the first deploy, before any live run.
- `cdk diff` after joining the Free plan showed `WebACLId` added: the console attached the web ACL
  to the distribution without going through CloudFormation, and `cdk diff` only compares
  templates. One `fan-up` with the ARN brings the template in line.
- Frimpong's 94' goal has an xG of 0.003 (StatsBomb's own value: 0.009). He shot from about 31 m out
  at a wide angle into an empty net: Neuer was near the halfway line (StatsBomb freeze frame). The model
  only sees distance and angle, not where the keeper is. A good example of what xG can't know.
- **Where the two seconds go.** Publishing is cheap: `EmitToPublishMs` is within about 60 ms of
  `EmitToProcessMs` at p95, one signed POST to AppSync. The time is spent before the processor runs.
  The Kinesis event source mapping waits up to 1 s (`maximum_batching_window_in_seconds`) to fill a
  batch, and the metric measures from the *earliest* event in the batch, so the first event of each
  batch waits longest. Phase 3 already showed the same 1.2 s p50. The next hop, AppSync to the
  browser, adds a few hundred ms more (page median 2.34 s, measured with the browser clock).
- **The trade-off for the post.** A batching window of 0 would cut most of that second, at the price
  of more, smaller Lambda invocations (more cost and more DynamoDB writes per event). For a fan page,
  two seconds is fine; TV is usually further behind than that. Under a second is a tuning choice, not
  a limit of the architecture. A candidate for Phase 6 (limits and costs).
- Two browsers, same state: both showed identical numbers at full time, and the same "pitch → this
  screen" value, since they got the same messages at the same moment.
