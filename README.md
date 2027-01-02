# Matchday in the Cloud

**The idea in 5 lines**

1. A football match is a data stream: about 4,000 events in 90 minutes (4,159 in Leverkusen 3-0 Bayern).
2. This project replays real Bundesliga matches (StatsBomb open data) as a live event stream on AWS.
3. A fully serverless pipeline ingests, processes and stores every event and computes expected goals (xG) for each shot.
4. A public fan page shows score, event feed and an xG race chart, updated live about two seconds after each event.
5. It is a learning model inspired by *Bundesliga Match Facts powered by AWS*, not a copy: it asks how far serverless goes, and where it stops.

## Architecture

![Matchday in the Cloud architecture](docs/diagrams/architecture-matchday.png)

How this compares with the real Bundesliga Match Facts architecture on AWS (MSK, stateful Fargate
containers, SageMaker): see [docs/architecture.md](docs/architecture.md).

```
Step Functions match clock + publisher Lambda
        │  (partition key matchId)
        ▼
Kinesis Data Streams (1 shard, provisioned) ── Firehose ──► S3 archive ──► Athena
        │
        ▼
processor Lambda ──► DynamoDB match state ◄── catch-up Lambda (late joiners)
        │        └─► EventBridge "goal" events ──► email, commentary Lambda (Bedrock)
        ▼
AppSync Events /matches/{matchId} ──► static fan page (S3 + CloudFront + WAF)
```

Four CDK stacks keep idle cost near zero:

| Stack | Lifetime | What is in it |
|---|---|---|
| **CoreStack** | always on | Budget alerts, stack watchdog, match bucket, publisher Lambda, Step Functions match clock, processor Lambda, DynamoDB match state, DLQ, MatchGoal rule (log group and email), archive bucket, Glue table and Athena workgroup, AppSync Events API and the catch-up Lambda, the load generator and the goal commentary Lambda (Bedrock). Nothing billed per hour. |
| **MatchdayStack** | one replay session | The 1-shard Kinesis stream ($0.018 per hour, the only hourly cost) and what is bound to it: the processor's event source mapping and the Firehose archive. **Destroy after every session.** |
| **FanStack** | always on | The public fan page: a private S3 bucket behind CloudFront on the flat-rate Free plan (WAF rate limit included, $0). Its own stack because the plan and its web ACL are set up in the console ([ADR 0006](docs/adr/0006-fan-page.md)). |
| **LoadTestStack** | one load-test session | A small Fargate task (0.25 vCPU, arm64) that reads the stream with in-memory state, in a VPC with no NAT gateway (~$0.016 per hour). Only for the Lambda vs Fargate comparison ([ADR 0007](docs/adr/0007-load-test-and-fargate.md)). **Destroy in the same session.** |

## Status

| Phase | Goal | Status |
|---|---|---|
| 0 | Setup and guardrails | ✅ done (CoreStack deployed, alerts tested) |
| 1 | Generator and event format | ✅ done (local replay, converter, synthetic mode) |
| 2 | Ingestion and the match clock | ✅ done (4,159 events into Kinesis at 10x in 10.9 min, in order; [ADR 0003](docs/adr/0003-match-clock-and-stream.md)) |
| 3 | Processing and match state | ✅ done (two replays, one fingerprint; poisoned record in the DLQ; Athena 14-9 shots; goal to EventBridge in 1.1 s; [ADR 0004](docs/adr/0004-processing-and-match-state.md)) |
| 4 | The xG model | ✅ done (Brier 0.0802 vs StatsBomb 0.0750 on 14,143 unseen shots; live state shows xG 1.01 - 0.87 next to 3-0; [ADR 0005](docs/adr/0005-xg-model.md)) |
| 5 | The live fan page | ✅ done (two browsers live plus a late joiner in sync; 101 of 101 live messages published; emitted → published p95 2.1 s; [ADR 0006](docs/adr/0006-fan-page.md)) |
| 6 | Limits, costs and lessons | 🚧 built (load test, Fargate consumer, cost report, AI goal commentary; [ADR 0007](docs/adr/0007-load-test-and-fargate.md), [ADR 0008](docs/adr/0008-goal-commentary-bedrock.md)); results pending |

The full plan with "done when" checks is in [docs/plan.md](docs/plan.md).

## Getting started

Follow [docs/setup-guide.md](docs/setup-guide.md) step by step. Short version:

```powershell
py -3.13 -m venv .venv; .venv\Scripts\Activate.ps1
make install
make test
make synth BUDGET_EMAIL=you@example.com
make core-up BUDGET_EMAIL=you@example.com   # deploys CoreStack (needs AWS credentials)
```

### Replay a match locally (no AWS)

```powershell
python -m generator matches                            # the 34 Leverkusen 2023/24 matches and their ids
python -m generator replay --match 3895232 --speed 60  # Leverkusen 3-0 Bayern in about 98 seconds
python -m generator replay --synthetic --seed 7 --speed 0 --only Shot
python -m generator stats --match 3895232              # numbers: events, types, sizes
```

The first run downloads the match from StatsBomb open data into `data/` (git-ignored). Every event is
converted to the [event envelope](services/common/envelope.py); see
[ADR 0002](docs/adr/0002-event-envelope.md).

### Replay a match in the cloud (Phase 2)

```powershell
make upload MATCH=3895232                          # free: needs CoreStack only
make matchday-up BUDGET_EMAIL=you@example.com      # the Kinesis stream: billing starts
make tail MATCH=3895232                            # terminal 2: prints the stream, checks the order
make replay MATCH=3895232                          # terminal 1: match clock at 10x, about 10 minutes
make matchday-down BUDGET_EMAIL=you@example.com    # billing stops
```

### Process, poison and query (Phase 3)

```powershell
make replay MATCH=3895232 ; make state MATCH=3895232   # score sheet from DynamoDB + fingerprint
make replay MATCH=3895232 SPEED=60                     # same match again: the fingerprint must not change
make poison MATCH=3895232 ; make dlq                   # one unreadable record ends in the DLQ
make shots                                             # Athena: shots per team from the Firehose archive
```

### My own xG model (Phase 4)

A logistic regression on seven features (distance, angle, header, other body part, free kick, first
time, under pressure), trained on every men's match in the StatsBomb open data. It ships as plain
coefficients in [`services/common/xg_model.json`](services/common/xg_model.json), and the processor
scores each shot in pure Python, with no ML endpoint.

| Model, 14,143 test shots from unseen matches | Brier | Log loss |
|---|---|---|
| Mine | 0.0802 | 0.2803 |
| StatsBomb xG (also sees goalkeeper and defenders) | 0.0750 | 0.2631 |
| Constant rate | 0.0955 | 0.3400 |

![Calibration of my xG vs StatsBomb xG](model/results/calibration.png)

```powershell
python -m pip install -r requirements-model.txt   # local only, never in Lambda
make shots-data ; make train-xg                  # optional: about 8 GB streamed, about 45 MB kept
```

Walkthrough: [model/train_xg.ipynb](model/train_xg.ipynb). Design: [ADR 0005](docs/adr/0005-xg-model.md).

### The live fan page (Phase 5)

The processor publishes one message per batch (state plus new key events) to the AppSync Events channel
`/matches/{matchId}`. The page subscribes over a WebSocket, and a browser that joins late first reads
the current state from a catch-up Lambda behind CloudFront. Score, xG race chart and event feed, in
vanilla JavaScript with no build step ([web/](web/)).

```powershell
make web-demo ; make web-local     # no AWS: open http://localhost:8000/?demo=1
make fan-up BUDGET_EMAIL=you@example.com ; make web-up ; make fan-url   # free, see the setup guide
make latency                       # p50/p95/p99 from CloudWatch after a replay
```

| Latency per batch (CloudWatch, one 10x replay, 101 batches) | p50 | p95 | p99 |
|---|---|---|---|
| Emitted → processed (`EmitToProcessMs`) | 1.23 s | 2.09 s | 2.25 s |
| Emitted → published to the page (`EmitToPublishMs`) | 1.23 s | 2.15 s | 2.25 s |

Publishing itself adds about 60 ms at p95. Most of the time is the event source mapping's 1-second
batching window, measured from the earliest event in each batch. The page showed a median of 2.34 s
from emit to screen (browser clock, approximate).

### Limits, costs and lessons (Phase 6)

- **Where one shard breaks:** synthetic tracking data (22 players and the ball, 25 frames a second per
  match, one ~570-byte record per frame) sent in steps of 1 to 50 matches, read once by the Lambda
  processor and once by a stateful Fargate task. Method and results: [docs/load-test.md](docs/load-test.md).
- **What one replay costs:** bottom-up about 3.5 cents per session, half of it the idle shard-hour;
  measured with Cost Explorer (`make cost DAY=...`): [docs/costs.md](docs/costs.md).
- **Where serverless stops:** MSK, Managed Flink and Fargate priced against this design, and what I
  would move: [docs/serverless-vs-production.md](docs/serverless-vs-production.md).
- **AI goal commentary:** Claude Haiku on Amazon Bedrock writes one factual sentence per goal, shown
  under the goal and labelled as AI ([ADR 0008](docs/adr/0008-goal-commentary-bedrock.md)).

```powershell
make tracking                        # no AWS: preview the synthetic frames
make load-test ; make load-report    # with MatchdayStack up, see the setup guide
make cost DAY=2027-01-01             # Cost Explorer, $0.01 per call, 2 calls
```

> **Cost warning:** MatchdayStack holds a Kinesis shard billed per hour ($0.018, even when idle).
> Run `make matchday-down BUDGET_EMAIL=...` at the end of every session. The watchdog emails
> you if it has been up for more than 6 hours. LoadTestStack (Phase 6) bills per hour too and is
> not watched: `make loadtest-down` in the same session.

## Data and credits

Match data: [Hudl StatsBomb open data](https://github.com/statsbomb/open-data). Thanks to StatsBomb for making it free.

This is an independent learning project. It is not affiliated with, endorsed by or connected to the
Bundesliga, DFL, any club, or AWS. No league or club logos are used.
