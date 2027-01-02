# Matchday in the Cloud: project plan

Serverless Bundesliga match data simulator. Plan written 8 December 2026; copied here so Claude Code
can read the phase goals and "done when" checks. The repository's CLAUDE.md holds the working rules.

## Summary

Matchday in the Cloud is a fully serverless AWS pipeline that replays a football match as a live event
stream, computes one live "match fact" (expected goals per shot) and pushes it to a fan-facing web page
within about a second. It is built in 7 phases at about 4 to 6 hours a week (roughly 13 weeks), costs a
few euros a month when idle, and every phase ends with something you can demo and write a post about.

The project is a teaching model of Bundesliga Match Facts powered by AWS, not a copy of it. The real
system works on optical tracking data (player and ball positions many times a second) plus official event
data, and runs trained machine-learning models. This project does not have that data. Every post says so
openly: "this is how I would build it, and here is where the real thing is harder" is a stronger story for
the AWS Community than a pretend replica.

What you end up with:

- A match event generator that replays a real open-data match (or a synthetic one) at real speed or 10x.
- Streaming ingestion, stateless enrichment and a stateful match-state store, all serverless.
- A simple, explainable xG model trained on open data, served from Lambda.
- A live fan page (scoreboard, event feed, xG race chart) updated over WebSockets.
- Infrastructure as code, cost alarms, a one-command teardown, and a public GitHub repo.

## Critical notes

1. **The real system is not "just Lambda".** AWS describes the production pipeline as a WebSocket feed into
   Amazon MSK, with one stateful Fargate container per statistic and per game, SageMaker models, and
   Lambda only at the edges (AWS for M&E blog). Claiming "Match Facts runs on Lambda" would be wrong. The
   honest angle: "how far can a fully serverless design go, and where does it stop?" Phase 6 answers that
   with a measured comparison.
2. **Data volume is three orders of magnitude apart.** The real feed carries over 3.6 million events per
   match, mostly positional tracking. Open event data has about 3,400 events per match. The pipeline proves
   the pattern, not the scale. A synthetic tracking-data mode (Phase 6) load-tests closer to reality.
3. **Streaming is the cost trap, not compute.** Kinesis on-demand bills $0.040 per stream-hour even when
   idle, about $29 a month. The stream lives in a separate MatchdayStack that is deployed before a replay
   and destroyed after.
4. **Data licence and branding.** Credit StatsBomb as the data source. No Bundesliga or club logos, no
   official "Match Facts" visual style. Call the metric by its generic name (expected goals, xG).

## Decisions

| Topic | Decision |
|---|---|
| Language | Python everywhere: CDK, Lambdas, generator, xG model. Only the small fan page is HTML and JavaScript |
| AWS account | Existing account (created around 3 April 2026), budget alarms already set, about $150 in credits usable until around 3 April 2027 |
| Exam | Solutions Architect Associate around 23 December 2026 |
| Match | Leverkusen 3-0 FC Bayern (10 February 2024) as the default replay; the 2-2 in Munich (September 2023) as the second match |
| Fan page | Public, with CloudFront and a WAF rate limit |

## Architecture

Nine serverless components in two stacks carry each event from the replayed match to the fan's screen.
Only MatchdayStack components are deployed for a replay session, which keeps idle cost near zero.

```
generator (Step Functions match clock + publisher Lambda)
  -> Kinesis (1 shard, partition key matchId)
  -> processor Lambda -> DynamoDB match state
                      -> EventBridge "goal" events
  -> Firehose -> S3 archive (Athena)
  -> AppSync Events channel /matches/{matchId} -> static fan page (S3 + CloudFront)
Late joiners read current state from a catch-up Lambda function URL.
```

Supporting parts: Firehose copies the raw stream to S3 for Athena, an SQS queue catches records the
processor cannot handle, and EventBridge carries "goal" events for later extras such as notifications.

## Tech choices

| Area | Choice | Why | Alternative considered |
|---|---|---|---|
| IaC | AWS CDK v2 in Python, two stacks: CoreStack (always on, near-zero idle cost) and MatchdayStack (stream and replay, per session) | Most common IaC in the AWS Community, good L2 constructs; Python keeps one language | AWS SAM: simpler, weaker for multi-stack and the web page |
| Lambda code | Python 3.13 with Powertools for AWS Lambda (logging, metrics, tracing, idempotency, batch processing) | Same language as the data and ML work; production patterns for free | TypeScript end to end |
| Match data | StatsBomb open data, Leverkusen 2023/24 (34 matches, about 3,400 events each) | Real Bundesliga matches, free, with shot locations and StatsBomb xG to compare against | Fully synthetic generator (kept as fallback and for load tests) |
| Match clock | Step Functions Standard workflow: loop of "publish next minute" Lambda plus a Wait state | A 95-minute replay outlives Lambda's 15-minute limit; visual "match clock" for posts | Local Python script (Phase 1 only) |
| Ingestion | Kinesis Data Streams, provisioned, 1 shard, partition key matchId | Ordered per match, replayable, same pattern as the real MSK bus; about $0.015/hour | SQS FIFO: cheaper idle, no replay |
| Processing | Lambda with Kinesis event source mapping, batch window 1 s, bisect on error, SQS on-failure destination | Serverless stream processing with clear failure handling | Managed Service for Apache Flink (Phase 6 comparison only) |
| Match state | DynamoDB on-demand, single table, idempotent writes keyed on eventId | Late-joining fans need current score and xG totals; conditional writes stop double counting | ElastiCache: not serverless-cheap |
| Fan push | AppSync Events, channel /matches/{matchId} | Managed WebSocket pub/sub, no connection table; $1.00 per million operations | API Gateway WebSocket API with own connection table |
| Archive | Data Firehose to S3, queried with Athena | Post-match analysis, easy "data lake" post | Lambda writing to S3 directly |
| Fan page | Static HTML and vanilla JS on S3 behind CloudFront (flat-rate Free plan) with a WAF rate limit | No framework, loads in under a second | React or Amplify Hosting |

## Event format

The generator turns each StatsBomb event into a small, flat envelope. Everything downstream depends only on
this format (`services/common/envelope.py`), so the synthetic generator and the real data are interchangeable.

```json
{
  "eventId": "a1b2c3",
  "matchId": "3895232",
  "seq": 1412,
  "matchClock": "63:17",
  "period": 2,
  "type": "Shot",
  "team": "Bayer Leverkusen",
  "player": "Florian Wirtz",
  "location": [104.2, 33.8],
  "details": { "bodyPart": "Right Foot", "shotType": "Open Play", "outcome": "Goal" },
  "emittedAt": "2026-12-20T15:43:17.120Z"
}
```

## The match fact: expected goals (xG)

xG is the probability that a shot becomes a goal. A logistic regression is trained on all shots in
StatsBomb's free data, using distance to goal, shot angle, body part, shot type and whether it was a header.
Training happens once, offline. The model is a handful of coefficients in a JSON file, so the Lambda
computes xG with no ML endpoint and no extra cost. It is checked against StatsBomb's `shot_statsbomb_xg`
with a calibration plot. Stretch goal: SageMaker Serverless Inference to show the managed path.

## Phases and milestones

Each phase ends in a demo. Nothing is posted while building: each phase saves screenshots, numbers and notes
to `docs/posts/`. A phase is done only when its "done when" checks pass and destroying MatchdayStack leaves
nothing billable behind.

### Phase 0 – Kick-off: setup and guardrails
- **Build:** GitHub repo, CDK app skeleton with CoreStack and MatchdayStack, AWS Budgets alarm at $5 and $15,
  CDK bootstrap in eu-central-1, CLAUDE.md, CI that runs cdk synth and the tests.
- **Done when:** cdk deploy CoreStack succeeds, the budget email arrives as a test, and the README explains
  the idea in 5 lines.
- **Post angle:** "I'm rebuilding matchday in the cloud, in public. Here's the plan and the honest gap to the real thing."

### Phase 1 – The match as data: generator and event format
- **Build:** Python package that downloads Leverkusen 3-0 Bayern (and the 2-2 in Munich) from StatsBomb open
  data, converts it to the event envelope, and replays it locally with a speed factor (1x, 10x, 60x). A
  synthetic mode that generates a plausible random match in the same format. Unit tests for the converter.
- **Done when:** `python -m generator replay --match <matchId> --speed 60` prints the match in about 95
  seconds, in order, with the correct score at full time.
- **Post angle:** "A football match is a data stream: roughly 3,400 events in 90 minutes. What one of them looks like."

### Phase 2 – Kick-off in the cloud: ingestion and the match clock
- **Build:** MatchdayStack with a 1-shard Kinesis stream and a Step Functions workflow (the match clock) that
  calls a publisher Lambda once per match minute, with the wait scaled by the speed factor. Events land in
  Kinesis with matchId as partition key.
- **Done when:** starting the workflow replays a full match into Kinesis at 10x in about 10 minutes, and a
  small CLI consumer shows events in order.
- **Post angle:** "The match clock is a state machine." Screenshot of the Step Functions graph mid-match.

### Phase 3 – The first second after a goal: processing and match state
- **Build:** processor Lambda on the stream (batch window 1 s, partial batch failure reporting, bisect on
  error, SQS on-failure destination). It enriches events, updates match state in DynamoDB idempotently, and
  emits a "goal" event to EventBridge. Firehose archives the raw stream to S3; one Athena query on top.
- **Done when:** replaying the same match twice gives the same final state, a poisoned record lands in the
  DLQ without stopping the stream, and Athena returns shots per team.
- **Post angle:** "What happens to a goal in the first second", one event end to end, including failures.

### Phase 4 – My own match fact: the xG model
- **Build:** notebook that trains the logistic regression on all free StatsBomb shots, a calibration plot
  against StatsBomb xG, coefficients exported to `xg_model.json`, and the processor computing xG for every
  shot and running xG totals per team.
- **Done when:** the Brier score and calibration plot are in the repo, unit tests cover 5 known shots, and
  live state shows xG next to the score.
- **Post angle:** "I built my own expected-goals model. Here's how it compares, and why the real one needs tracking data."

### Phase 5 – Pitch to phone: the live fan page
- **Build:** AppSync Events API with channel /matches/{matchId}, a publisher step in the processor, a catch-up
  endpoint (Lambda function URL reading DynamoDB) for late joiners, and a static fan page on S3 and
  CloudFront with score, event feed and an xG race chart. CloudWatch metric for end-to-end latency
  (emittedAt to publish).
- **Done when:** two browsers watch the same replay live, a browser that joins at minute 60 shows the correct
  state, and p95 end-to-end latency is measured and published in the README.
- **Post angle:** "From pitch to phone in under a second", with a screen recording and real latency numbers.
- **Built differently on purpose:** the distribution and its bucket live in a third stack, FanStack,
  because the CloudFront flat-rate Free plan and its web ACL are set up in the console. The account's
  Lambda quota is 10 concurrent executions, so no reserved concurrency: a 2 s edge cache on catch-up and
  the WAF rate limit take its place (ADR 0006).

### Phase 6 – Full-time analysis: limits, costs and lessons
- **Build:** a synthetic positional-data mode (22 players and the ball at 25 frames a second) to load-test the
  stream; a cost report from Cost Explorer per replay; a written comparison of this design against the
  production design (MSK and stateful Fargate). Optional: one Amazon Bedrock call that writes a one-line
  commentary for each goal.
- **Done when:** you know at what event rate the 1-shard design breaks, what one replayed match costs in
  cents, and which parts you would move to containers or Flink.
- **Post angle:** "Where serverless stops": the series finale, with numbers, a cost breakdown and the repo link.
- **Built differently on purpose:** the tracking load is counted in its own metric (`TrackingLagMs`), so
  the replay latency from Phase 5 stays comparable; the processor skips tracking frames before any S3 or
  DynamoDB work. The Fargate task runs the public Lambda Python image with its source passed as the
  command, because there is no Docker to build an image, and its VPC has no NAT gateway. The goal
  commentary appears on the fan page only, not in the goal email, so the email never waits for a
  model (ADR 0007, ADR 0008).

## Timeline

| Phase | Weeks | Target finish | Exam topics it reinforces |
|---|---|---|---|
| 0 Setup and guardrails | 1 | 10 Jan 2027 | IAM roles and least privilege, AWS Budgets, cost allocation tags, CloudFormation |
| 1 Generator | 2 | 24 Jan 2027 | S3 storage classes and lifecycle rules |
| 2 Ingestion and match clock | 2 | 7 Feb 2027 | Kinesis vs SQS vs SNS vs EventBridge, Step Functions, Lambda limits |
| 3 Processing and state | 2 | 21 Feb 2027 | Lambda retries and DLQs, DynamoDB keys and capacity modes, Firehose, Athena |
| 4 xG model | 2 | 7 Mar 2027 | SageMaker vs code in Lambda |
| 5 Public fan page | 2 | 21 Mar 2027 | CloudFront, origin access control, WAF, CORS, API authentication |
| 6 Limits and lessons | 2 | 4 Apr 2027 | Scaling limits, Lambda vs Fargate, Kinesis vs MSK, cost analysis |

Credits run out around 3 April 2027. The whole build should cost well under $20. Run hourly-billed Phase 6
experiments (Flink, SageMaker) before that date, or skip them. At the end of each session, write two "why"
questions about a decision in `docs/exam-notes.md`.

## Cost guardrails and teardown

Target: under $5 a month idle and a few cents per replayed match.

| Item | How it bills | Rule in this project |
|---|---|---|
| Kinesis Data Streams | Provisioned $0.015 per shard-hour; on-demand $0.040 per stream-hour even idle (~$29/month) | Provisioned, 1 shard, MatchdayStack only. Destroy after every session |
| AppSync Events | $1.00 per million operations, $0.08 per million connection minutes; Free Tier 12 months | CoreStack; API key with short expiry |
| Lambda, DynamoDB on-demand, Step Functions, S3 | Per request, near zero at this scale | Always-on stack |
| CloudWatch Logs | Per GB ingested and stored | 7-day retention on every function, set in CDK |
| NAT Gateway, VPC endpoints | Per hour | Never used. No Lambda in a VPC |
| SageMaker endpoints, Managed Flink | Per hour while running | Phase 6 experiments only, own stack, destroyed the same day |

Guardrails built in Phase 0:

- AWS Budgets alerts at $5 (forecast) and $15 (actual), emailed.
- Cost allocation tag `project=matchday` on every resource, set once at the CDK app level.
- `make matchday-up` and `make matchday-down`; the README says to run down after every session.
- A scheduled Lambda in CoreStack that emails if MatchdayStack has existed for more than 6 hours.
- A WAF rate limit on the fan page and a 2 s edge cache on catch-up (Phase 5). Reserved concurrency of 5 was planned, but the account quota of 10 concurrent executions does not allow it (ADR 0006).

### Public fan page: estimated cost

About $0.30 a month (plus an optional domain), assuming 10 public replays a month, 100 viewers each and
about 300 pushed messages per match, with CloudFront on the flat-rate Free plan (includes WAF with IP rate
limiting). AppSync messages: 300,000 operations ≈ $0.30; connection time ≈ $0.01; catch-up Lambda and
DynamoDB reads ≈ $0. Main risk is abuse: the AppSync API key is subscribe-only with short expiry,
publishing uses IAM only, and the $5 budget alert stays on.

## Claude Code prompts per phase

Start each phase in plan mode, let Claude Code propose the plan, correct it, then build. Review every
`cdk diff` before deploying.

**Phase 0.** CDK v2 Python app in infra/ with empty CoreStack and MatchdayStack, the project=matchday tag
on the app, region eu-central-1. In CoreStack: an AWS Budgets budget with email alerts at $5 forecast and
$15 actual (email from a CDK context value). Python project with pytest, ruff and a Makefile with the
CLAUDE.md targets. GitHub Actions workflow that runs make test and make synth on every pull request. Do not
deploy anything.

**Phase 1.** Using statsbombpy, load the Leverkusen 2023/24 Bundesliga matches (competition_id 9,
season_id 281); default replay Leverkusen 3-0 FC Bayern, second match the 2-2 in Munich.
- `services/common/envelope.py`: the event envelope as a dataclass plus JSON (de)serialisation.
- `generator/convert.py`: maps StatsBomb events to envelopes, keeping only the needed fields.
- `generator/replay.py`: CLI that replays a match in order with a `--speed` factor, printing envelopes.
- `--synthetic` mode that generates a plausible random match in the same format.
- Save one converted match as `tests/fixtures/match_small.json`; unit tests for ordering, final score,
  envelope round trip. Cache raw downloads under `data/` (git-ignored).

**Phase 2.** All in MatchdayStack:
- Kinesis stream, provisioned, 1 shard, 24h retention.
- Publisher Lambda (Powertools) that reads the converted match from S3 and puts all events of one match
  minute to Kinesis with matchId as partition key, using put_records with retry of failed records.
- Step Functions Standard workflow: input {matchId, speed}; loop over minutes, call the publisher, Wait
  60/speed seconds; stop after the final whistle.
- `make replay` uploads the match to S3 and starts the workflow.
- A small local consumer script that tails the stream.
- CDK assertions tests for the stack. Show cdk diff before any deploy.

(Built differently on purpose: only the stream lives in MatchdayStack; the bucket, publisher and match clock
are free while idle and live in CoreStack. See ADR 0003.)

**Phase 3.**
- Processor Lambda on the stream: batch size 100, batching window 1 s, ReportBatchItemFailures, bisect on
  error, max 3 retries, SQS on-failure destination.
- DynamoDB table (on-demand) in CoreStack holding match state: score, minute, shots and cards per team, last
  20 events. Idempotent writes on eventId (Powertools idempotency or conditional writes).
- On a goal, put an event on the default EventBridge bus (detail-type MatchGoal).
- Firehose from Kinesis to S3 with date partitions, and a Glue table for Athena.
- Test: processing the fixture twice gives the same final state; a malformed record goes to the DLQ.

(Built as planned, with details in ADR 0004: the event source mapping and Firehose live in MatchdayStack
next to the stream; idempotency uses conditional DynamoDB transactions for key events; MatchGoal goes to a
log group and an email.)

**Phase 4.**
- `model/train_xg.ipynb`: all StatsBomb open-data shots, features (distance, angle, body part, shot type,
  header), scikit-learn logistic regression, Brier score and log loss, calibration vs `shot_statsbomb_xg`.
- Export intercept and coefficients to `model/xg_model.json`; no pickle files.
- `services/common/xg.py`: pure Python xG from an envelope and the JSON coefficients; tests for 5 known shots.
- Processor adds xg to every shot event and keeps running xG totals per team.
- Feature engineering choices in `docs/adr/0005-xg-model.md` (0004 is Phase 3).

(Built with two changes, see ADR 0005: the training is a script, `model/train_xg.py`, with a thin
notebook on top, and the model file is `services/common/xg_model.json`, because the Lambda package
contains only `services/`. Training uses every men's match in the open data; penalties get a fixed
value.)

**Phase 5.**
- AppSync Events API in CoreStack with namespace `matches`; the processor publishes each enriched event to
  /matches/{matchId}.
- Catch-up endpoint: Lambda function URL returning current match state, CORS limited to the CloudFront domain.
- `web/`: score, match clock, event feed, xG race chart (inline SVG, no framework). Loads state from the
  catch-up endpoint, then subscribes to the channel.
- S3 + CloudFront with origin access control, flat-rate Free plan, WAF rate-based rule; the catch-up
  function URL behind the same distribution (OAC for Lambda) so WAF covers it.
- AppSync auth: API key subscribe-only (short expiry), IAM for publishing.
- CloudWatch metric `EndToEndLatencyMs` and a small dashboard.
- Start with the list of resources and their expected monthly idle cost.

**Phase 6.**
- Synthetic positional-data mode: 22 players and the ball at 25 fps, same envelope with type Tracking.
- Load-test the 1-shard stream and find where Lambda iterator age starts to grow; results in `docs/load-test.md`.
- `docs/serverless-vs-production.md`: this design vs the production design (MSK, stateful Fargate,
  SageMaker) on latency, cost, state handling and operations.
- Cost of one replay from Cost Explorer by the project tag, in the README.
- No experiment stack left deployed at the end.

## Sources

- Behind the scenes: AWS real-time architecture for Bundesliga Match Facts, [AWS for M&E Blog](https://aws.amazon.com/blogs/media/)
- Free data: Bayer Leverkusen's Bundesliga season, Hudl StatsBomb ([open-data repository](https://github.com/statsbomb/open-data))
- [Amazon Kinesis Data Streams pricing](https://aws.amazon.com/kinesis/data-streams/pricing/)
- [AWS AppSync pricing](https://aws.amazon.com/appsync/pricing/)
- [What is AWS AppSync Events?](https://docs.aws.amazon.com/appsync/latest/eventapi/event-api-welcome.html)
- [CloudFront flat-rate pricing plans](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/flat-rate-pricing-plan.html)
- [AWS flat-rate plans announcement](https://aws.amazon.com/about-aws/whats-new/2025/11/aws-flat-rate-pricing-plans)
- [AWS Free Tier credits](https://aws.amazon.com/blogs/aws/aws-free-tier-update-new-customers-can-get-started-and-explore-aws-with-up-to-200-in-credits/)
- [SAA-C03 exam guide](https://docs.aws.amazon.com/aws-certification/latest/solutions-architect-associate-03/solutions-architect-associate-03.pdf)

Prices checked on 8 December 2026 (us-east-1 list prices; Frankfurt is usually slightly higher).
