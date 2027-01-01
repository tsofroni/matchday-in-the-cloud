# Phase 5 post notes: "From pitch to phone"

Raw material for the post. Nothing is published while building. Working title: "From pitch to phone in
under a second". Keep or change "under a second" once the numbers are in (see Results).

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

- [ ] Screen recording: two browsers side by side during the replay, both updating at the same moment
- [ ] Screenshot: a third browser opened at minute 60 or later shows the correct score and xG at once
- [ ] Screenshot: the page at full time (3:0, xG 1.01 – 0.87, the race chart)
- [ ] Measured: `make latency` right after the replay (p50 / p95 / p99 of both metrics)
- [ ] Screenshot: CloudWatch → Metrics → Matchday → service → `EmitToPublishMs`, p95
- [ ] Measured: the page's "pitch → this screen" median over the replay
- [ ] Measured: `PublishFailed` sum over the replay (expected 0)
- [ ] Screenshot: CloudFront → the distribution → Security: the Free plan and the rate-limit rule
- [ ] Measured: cost of the session (Cost Explorer, the day after, Credit excluded)

## Results

| Item | Value |
|---|---|
| Replay | pending (match 3895232, 10x) |
| EmitToProcessMs p50 / p95 / p99 | pending |
| EmitToPublishMs p50 / p95 / p99 | pending |
| Page "pitch → this screen", median | pending |
| Live messages published / failed | pending |
| Join at minute 60: score and xG shown | pending |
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
