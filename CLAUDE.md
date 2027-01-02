# Matchday in the Cloud

A serverless AWS pipeline that replays football matches as a live event stream,
computes expected goals (xG) per shot, and pushes live match facts to a fan web page.
It is a learning model inspired by Bundesliga Match Facts powered by AWS, not a copy of it.

## Architecture (one line per hop)
generator (Step Functions match clock + publisher Lambda) -> Kinesis (1 shard, partition key matchId)
-> processor Lambda -> DynamoDB match state + EventBridge "goal" events + Firehose -> S3 archive
-> AppSync Events channel /matches/{matchId} (one message per batch) -> static fan page (S3 + CloudFront)
Late joiners read current state from a catch-up Lambda function URL behind the same CloudFront.
Goal events also trigger a commentary Lambda (Claude Haiku on Bedrock, one sentence per goal, ADR 0008).
Phase 6 load test: loadgen Lambda -> synthetic tracking frames on the same shard -> processor (counts
only) or a stateful Fargate consumer in LoadTestStack (ADR 0007).

## Repository layout
- infra/            AWS CDK v2 app in Python. Four stacks: CoreStack (always on: budget, watchdog, match bucket, publisher, match clock, processor, match state table, DLQ, goal rule, archive, Glue/Athena, AppSync Events API, catch-up Lambda, loadgen and commentary Lambdas), MatchdayStack (the Kinesis stream plus its event source mapping and Firehose, deployed per session), FanStack (site bucket + CloudFront, subscribed to the Free plan in the console; ADR 0006) and LoadTestStack (public-subnet VPC, no NAT, one Fargate consumer; only for a load-test session, ADR 0007); shared fixed names in infra/stacks/names.py; infra/build_layers.py builds the commentary layer with pip (no Docker) into build/ (git-ignored)
- services/         Python 3.13 Lambda handlers, one folder per function, shared code in services/common/
- generator/        Python package: StatsBomb converter, local replay CLI, synthetic match mode, Phase 6 load test, load report and Cost Explorer report (generator/limits.py)
- model/            xG download and training scripts, notebook, results/ (metrics, plots); the exported model is services/common/xg_model.json
- web/              static fan page, vanilla HTML/CSS/JS, no build step; web/demo.json = recorded live messages for ?demo=1
- tests/            pytest unit tests; tests/fixtures/ holds one small recorded match
- docs/             architecture notes, decisions (docs/adr/), post drafts per phase; Phase 6: load-test.md, costs.md, serverless-vs-production.md

## Commands
Activate the venv first (.venv\Scripts\Activate.ps1 on Windows). CDK targets need BUDGET_EMAIL=<address>
(passed as CDK context budgetEmail, never hard-coded); set AWS_PROFILE for anything that talks to AWS.
- make install         install Python dependencies into the active environment
- make lint            ruff check + ruff format --check
- make test            run pytest (Lambdas, generator, CDK assertions)
- make diff            cdk diff all stacks (show this before any deploy)
- make synth           cdk synth all stacks
- make core-up         deploy CoreStack
- make matchday-up     deploy MatchdayStack
- make matchday-down   destroy MatchdayStack (run after every session)
- make upload MATCH=<id>   upload a converted match to the match bucket (CoreStack only, free)
- make replay MATCH=<id> SPEED=10   upload + start the Step Functions match clock (needs MatchdayStack)
- make tail MATCH=<id>     print the Kinesis stream and check the order by seq
- make state MATCH=<id>    match state from DynamoDB with a fingerprint (reset-state deletes it)
- make poison MATCH=<id>   put one unreadable record on the stream; make dlq shows the DLQ pointer and the record
- make shots               Athena named query: shots per team from the Firehose archive
- make shots-data / make train-xg / make notebook   xG training, local only (requirements-model.txt); train-xg rewrites services/common/xg_model.json and tests/fixtures/xg_known_shots.json
- make fan-up / make fan-diff   deploy or diff FanStack; after the Free plan subscription always add FAN_WEB_ACL=<web ACL ARN>
- make web-up / make fan-url MATCH=<id>   upload web/ and invalidate; print the page link
- make latency [MINUTES=120]   p50/p95/p99 of EmitToProcessMs and EmitToPublishMs from CloudWatch
- make web-demo / make web-local   regenerate web/demo.json (needs requirements-dev) / serve web/ on :8000, open ?demo=1
- make layers             build the commentary layer (pip, linux arm64 wheels); synth, diff and deploys run it first
- make commentary-check MATCH=<id>   invoke the commentary Lambda for the last stored goal
- make cost [DAY=YYYY-MM-DD]   Cost Explorer by service, project tag and account, credits excluded ($0.01 per call, 2 calls)
- make load-test [STEPS=1,5,10 STEP_SECONDS=60] / make load-report [LOAD_MINUTES=15]   needs MatchdayStack
- make loadtest-up / make loadtest-down   deploy or destroy LoadTestStack (Fargate, bills per hour)
- make matchday-up PROCESSOR=off | BATCH_SIZE=1000 | BATCH_WINDOW=0   mapping settings; defaults unchanged without them
- make tracking           preview synthetic tracking frames, no AWS
- make diagrams           render docs/diagrams/*.png (requirements-docs.txt + Graphviz); keep docs/architecture.md in sync when the architecture changes
- python -m generator replay --match <id> --speed 60   local replay, no AWS (make replay-local MATCH=<id> SPEED=60)
- python -m generator replay --synthetic --seed 7 --speed 0 --only Shot   synthetic match, no waiting
- python -m generator matches | convert --match <id> | stats --match <id>   list, convert to data/converted/, numbers
- Default match ids: 3895232 = Leverkusen 3-0 Bayern (10 Feb 2024), 3895074 = Bayern 2-2 Leverkusen (15 Sep 2023)

## Rules
- Region eu-central-1. Every resource gets the tag project=matchday (set once on the CDK app).
- Cost first: nothing that bills per hour goes in CoreStack. No NAT gateway ever; a VPC only in LoadTestStack (public subnet, destroyed the same session).
  Kinesis is provisioned with 1 shard and lives only in MatchdayStack. Never use Kinesis on-demand mode.
  MatchdayStack holds only what bills per hour and what is bound to the stream (event source mapping,
  Firehose); the stacks find each other's resources by fixed names (infra/stacks/names.py) or an SSM
  parameter, never by a cross-stack reference (ADR 0003, ADR 0004).
- Every Lambda: Powertools for AWS Lambda (Logger, Tracer, Metrics), 7-day log retention,
  explicit timeout and memory, least-privilege IAM via CDK grant methods (no wildcard actions).
- Stream processing must be idempotent (key on eventId) and use partial batch failure reporting.
- All downstream code depends only on the event envelope in services/common/envelope.py. Change it only on purpose, with a test.
- Never commit AWS credentials, account IDs or the StatsBomb raw data dump. Cache raw data under data/ (git-ignored).
- Credit StatsBomb as data source in the README and on the fan page. No Bundesliga or club logos.
- Before saying a task is done: make test and make synth pass. For infra changes, show the cdk diff summary.
- Keep changes small: one phase at a time, one pull request per milestone.
- Python everywhere (CDK, Lambdas, generator, model). The only exception is the small vanilla JS fan page in web/.
- Default replay: Bayer Leverkusen 3-0 FC Bayern, February 2024 (StatsBomb competition_id 9, season_id 281); second match: FC Bayern 2-2 Leverkusen, September 2023.
- The fan page is public: CloudFront on the flat-rate Free plan with a WAF rate-based rule; catch-up function URL behind the same distribution; AppSync API key is subscribe-only with short expiry, publishing uses IAM.
- At the end of each session, add two exam-style questions about the decisions made to docs/exam-notes.md, and save screenshots and numbers for later posts to docs/posts/.

## Current phase
Phase 6 – limits, costs and lessons: built 2027-01-02, AWS runs and results pending. Phase 0 done on 2026-12-17, Phase 1 on 2026-12-30, Phase 2 on 2026-12-31, Phase 3, Phase 4 and Phase 5 on 2027-01-01. (Update this line as you progress; see docs/plan.md for phase goals and "done when" checks)
