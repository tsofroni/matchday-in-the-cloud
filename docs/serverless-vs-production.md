# Where serverless stops: this design vs a production match-data platform

Phase 6 question: **which parts would move to containers or Flink?** This compares the design in this
repo with what a production feed of tracking data needs, using the load test
([load-test.md](load-test.md)) and the cost figures ([costs.md](costs.md)).

Prices: eu-central-1 list prices from the AWS Price List API, read on 2 January 2027.

## The two workloads

| | This repo (event data) | Production (tracking data) |
|---|---|---|
| Records per match | ~3,400 events | ~3.6 million positions, or 135,000 frames of 23 objects |
| Rate per match | a few per second at 10x | 25 frames/s (675 positions/s) for 90+ minutes |
| Work per record | decode, enrich, xG, one idempotent DynamoDB write | running state per player: distance, speed, sprints, pressure, formations; windows over seconds |
| State | small, per match, in DynamoDB | large, per player, updated 25 times a second |
| Consumers | processor, Firehose | analytics, broadcast graphics, betting feeds, apps, archive: many, each with its own speed |
| Latency target | a few seconds to the page | well under a second to broadcast graphics |

The event-data pipeline is exactly what serverless is good at: low, bursty volume, little state,
idle most of the week. Tracking data is the opposite on every line.

## Where this design hits limits

Measured numbers: see [load-test.md](load-test.md) (*pending your run*).

1. **Shard write limit: 1,000 records/s.** With one frame per record that is 40 matches at once.
   One Bundesliga matchday (9 matches, 225 frames/s) fits; several leagues don't. More shards scale
   linearly ($0.018 per shard-hour each), so this is a cost line, not a wall.
2. **Shard read limit: 5 `GetRecords` calls/s, shared.** Every extra consumer takes a share. With
   the processor and Firehose already reading, a third or fourth consumer pushes everyone into read
   throttling. Enhanced fan-out gives each consumer its own 2 MB/s, at $0.018 per consumer-shard hour
   plus $0.0156 per GB.
3. **Lambda processes one batch per shard at a time.** The parallelization factor (up to 10 batches
   per shard) is the usual fix, but this account allows **10 concurrent Lambda executions in total**,
   shared with the publisher, catch-up and commentary. A new account hits this before it hits Kinesis.
4. **Lambda keeps no state between invocations.** Distance per player needs the last position of
   every player. In Lambda that means a DynamoDB read and write per frame or per batch: 25 writes a
   second per match (135,000 a match) at $0.7625 per million is about $0.10 per match in writes alone, plus latency. The
   Fargate consumer keeps it in memory for free.
5. **Step Functions per event would not scale.** One transition per match minute costs fractions of
   a cent; one per tracking frame (135,000 per match) would cost $3.38 per match.

## Production designs, priced

| Option | What you get | Smallest sensible setup | Per hour | Per month (24/7) |
|---|---|---|---:|---:|
| **Kinesis, 1 shard** (this repo) | 1,000 rec/s in, 2 MB/s out shared | 1 shard | $0.018 | $13 |
| Kinesis, 4 shards + 2 enhanced fan-out consumers | ~4,000 rec/s, dedicated reads | 4 shards, 2 × 4 consumer-shards | $0.216 | $158 |
| **Amazon MSK provisioned** | Kafka: long retention, replay, many consumer groups, the Kafka ecosystem | 3 × `kafka.m7g.large` (one per AZ) plus storage at $0.119 per GB-month | $0.73 | ~$535 + storage |
| MSK Express brokers | faster scaling, less storage management | 3 × `express.m7g.large` | $1.47 | ~$1,070 + data |
| MSK Serverless | Kafka without brokers | 1 cluster + partitions + data | $0.90 + $0.0018 per partition + $0.12/GB in | ~$660 + |
| **Managed Service for Apache Flink** | stateful stream processing, windows, exactly-once checkpoints | 1 KPU + 1 KPU orchestration | $0.264 | ~$193 |
| **Fargate consumer** (tested here) | a long-running process with in-memory state | 0.25 vCPU, 0.5 GB arm64 + public IPv4 | $0.016 | ~$12 |
| Lambda consumer (this repo) | managed polling, no servers, no state | — | $0 idle | per use |

Notes:

- MSK needs a VPC, and clients in private subnets usually need a NAT gateway or VPC endpoints for AWS
  APIs: about $0.05 per hour each, more than the Fargate task itself.
- Flink bills 50 GB of running application storage per KPU, at $0.119 per GB-month.
- The Fargate figure is for this tiny test. A production consumer would run at least two tasks in two
  AZs, with checkpoints of its state (for example in DynamoDB or S3) so a restarted task can resume.

## Lambda vs Fargate, measured

| | Lambda consumer | Fargate consumer |
|---|---|---|
| Highest rate without falling behind | *pending* | *pending* |
| State across records | none (by design) | distance per player, in memory |
| Idle cost | $0 | $0.016 an hour, even with no traffic |
| Deploy and operate | one CDK resource | VPC, cluster, task definition, service, logs; restart and checkpoint logic is yours |
| Scaling | automatic, up to the parallelization factor and the account's concurrency | one task per shard; more shards need a lease table (KCL) |

## Verdict: what I would move

| Part | Today | In production | Why |
|---|---|---|---|
| Ingestion | Kinesis, 1 shard | **Kinesis with more shards and enhanced fan-out**, or **MSK** when Kafka consumers, long retention or cross-team replay are needed | The shard limits are linear and known; MSK pays off with many consumer groups and the Kafka ecosystem, not at this volume |
| Key events (score, xG, goals) | Lambda + DynamoDB | **stays serverless** | Low volume, spiky, idempotent writes; Lambda and DynamoDB cost nothing when no match is on |
| Tracking analytics (distance, speed, pressure) | — (only counted) | **Managed Flink**, or a **Fargate/ECS consumer** when the logic is simple | Needs state per player at 25 Hz and windows; Lambda can't hold state and processes one batch per shard at a time |
| Match clock | Step Functions | **gone** | A live feed has its own clock; the state machine exists only to replay |
| Fan push | AppSync Events | **stays serverless** | Managed WebSockets scale with the audience; $1 per million operations |
| Archive | Firehose to S3, Athena | **stays serverless** | Already decoupled and pay-per-GB; Parquet conversion becomes worth it at tracking volumes |
| Goal commentary | Lambda + Bedrock | **stays serverless** | A few calls per match |

**Where serverless stops:** at the first piece of *stateful, high-frequency* stream processing. The
stream itself scales by adding shards, and everything event-shaped (goals, score, fan push, archive)
stays serverless and free when idle. The per-player state at 25 Hz is where a long-running process,
Fargate or Flink, is simpler, faster and cheaper than pretending a stateless function has memory.

*Filled with your numbers after the run: the break rate and the Lambda vs Fargate row.*
