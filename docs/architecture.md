# Architecture: the real Bundesliga Match Facts and this learning model

Two diagrams side by side: the production system as AWS and Sportec Solutions describe it in public,
and this project's serverless model of it. The comparison table below lists the differences.

The PNGs are generated from code in [docs/diagrams/](diagrams/) with the
[diagrams](https://diagrams.mingrammer.com/) library and Graphviz (`make diagrams`). The Mermaid versions
below each PNG show the same flows as text; GitHub renders them, and they are easy to review in a diff.

## 1. The real system: Bundesliga Match Facts on AWS

![Bundesliga Match Facts on AWS, simplified](diagrams/architecture-real.png)

**Source:** AWS for M&E Blog,
[Behind the scenes: AWS real-time architecture for Bundesliga Match Facts](https://aws.amazon.com/blogs/media/behind-the-scenes-aws-real-time-architecture-for-bundesliga-match-facts/)
(December 2023, co-authored by Sportec Solutions), its figures 2 and 3 and its text. The diagram is
simplified and drawn only from that article. It is not an official diagram, and the real system has
certainly changed since.

What the article describes:

- **Orchestration:** an EventBridge Scheduler runs a Lambda function that checks if a game is running
  and starts the ECS tasks for that match.
- **Ingestion:** a container (DataIngress) holds a WebSocket connection to the upstream data source and
  forwards live data to Amazon MSK. Metadata arrives as HTTPS pushes on API Gateway and goes through
  a Lambda function into MSK.
- **The bus:** an Amazon MSK (Kafka) cluster connects all parts. Every component subscribes to topics
  and writes its output back to MSK.
- **Match Facts:** stateful containers on ECS with Fargate, per statistic and per game (15 Match Facts
  per game). They use ML models hosted on SageMaker endpoints.
- **Outputs:** a Lambda function (SendOut) sends results back to the data source, which delivers them to
  broadcasters and the app. Another Lambda function (SaveResult) writes them to Aurora Serverless for BI and quality
  dashboards. S3 keeps all inputs and outputs for archive, game simulation and analysis; DynamoDB
  tables are also used.
- **Scale:** over 3.6 million events per match (player and ball positions, curated events, metadata).
  Logs and traces go to Datadog.

```mermaid
flowchart LR
  feeds[("Upstream data source<br/>positions, events, metadata")]
  subgraph aws["AWS"]
    sched["EventBridge Scheduler"] --> check["Lambda: game running?"]
    check -- "starts tasks" --> ingress["Fargate: DataIngress<br/>WebSocket client"]
    api["API Gateway<br/>metadata pushes"] --> feedl["Lambda: feed ingestion"]
    msk{{"Amazon MSK<br/>central event bus"}}
    ingress --> msk
    feedl --> msk
    msk <--> bmf["Fargate: 15 stateful<br/>Match Fact containers"]
    bmf --> sm["SageMaker endpoints"]
    msk --> sendout["Lambda: SendOut"]
    msk --> save["Lambda: SaveResult"] --> aurora[("Aurora Serverless<br/>BI dashboards")]
    msk --> s3[("S3 archive")]
  end
  feeds -- "WebSocket" --> ingress
  feeds -- "HTTPS" --> api
  sendout --> out["Data source, then broadcasters,<br/>app and website"]
```

## 2. This project: Matchday in the Cloud

![Matchday in the Cloud architecture](diagrams/architecture-matchday.png)

Everything shown is built and tested (Phases 0–6). The orange box is **MatchdayStack**, deployed for a
replay session and destroyed afterwards. It holds the only part billed per hour, the Kinesis shard,
plus the two consumers bound to the stream: the event source mapping of the processor and the Firehose
archive. **FanStack** holds the public page: a private S3 bucket behind CloudFront on the flat-rate Free
plan, with the WAF web ACL the plan attaches. Everything else is **CoreStack**. Both cost nothing while
idle ([ADR 0001](adr/0001-two-stacks-and-cost-guardrails.md),
[ADR 0003](adr/0003-match-clock-and-stream.md),
[ADR 0004](adr/0004-processing-and-match-state.md), [ADR 0006](adr/0006-fan-page.md)).
Phase 6 adds a load generator and a goal commentary Lambda (Claude Haiku on Bedrock) to CoreStack, and
**LoadTestStack**, a second orange box: one Fargate task that reads the stream with in-memory state,
deployed only for a load-test session ([ADR 0007](adr/0007-load-test-and-fargate.md),
[ADR 0008](adr/0008-goal-commentary-bedrock.md)). Where this design stops and what would move to Flink or
containers: [serverless-vs-production.md](serverless-vs-production.md).

```mermaid
flowchart LR
  subgraph local["Local machine"]
    sb[("StatsBomb open data")] --> gen["generator CLI"]
    tail["make tail"]
  end
  subgraph core1["CoreStack: replay"]
    bucket[("S3 match bucket")]
    clock["Step Functions<br/>match clock"]
    pub["Lambda publisher"]
  end
  subgraph md["MatchdayStack: $0.018 per hour"]
    kds{{"Kinesis<br/>1 shard, key matchId"}}
    fh["Firehose<br/>60 s, gzip"]
  end
  subgraph core2["CoreStack: processing"]
    proc["Lambda processor<br/>(state, goals, xG)"]
    ddb[("DynamoDB match state")]
    eb["EventBridge MatchGoal"]
    goal["Log group + email"]
    sqs["SQS DLQ"]
    arch[("S3 archive")]
    ath["Glue table + Athena"]
  end
  subgraph core3["CoreStack: live updates"]
    appsync["AppSync Events<br/>/matches/{id}"]
    catch["Catch-up Lambda<br/>function URL, IAM auth"]
  end
  subgraph fan["FanStack: CloudFront Free plan"]
    cdn["CloudFront + WAF<br/>2 s cache on /api"]
    site[("S3 site bucket")]
  end
  subgraph core4["CoreStack: Phase 6"]
    lg["Load generator Lambda<br/>tracking frames"]
    com["Commentary Lambda"]
    br["Bedrock<br/>Claude Haiku 5.5"]
  end
  subgraph lt["LoadTestStack: ~$0.016 per hour"]
    fg["Fargate consumer<br/>state in memory, no NAT"]
  end
  fans(["Fans in the browser"])

  gen -- "upload" --> bucket
  gen -- "start execution" --> clock
  clock -- "every match minute" --> pub
  bucket -- "read once" --> pub
  pub -- "put_records" --> kds
  kds -- "GetRecords" --> tail
  kds -- "batches of 100, 1 s" --> proc
  kds -- "after 3 retries" --> sqs
  proc -- "key events, transaction" --> ddb
  proc -- "PutEvents" --> eb --> goal
  kds --> fh --> arch --> ath
  proc -- "one message per batch" --> appsync
  appsync -- "WebSocket push" --> fans
  ddb -- "state + key events" --> catch -- "/api/* (OAC)" --> cdn
  site -- "/ (OAC)" --> cdn -- "page, catch-up" --> fans
  lg -- "put_records" --> kds
  kds -- "GetRecords loop" --> fg
  eb -- "MatchGoal" --> com -- "one call per goal" --> br
  com -- "text once" --> ddb
  com -- "commentary message" --> appsync
```

## 3. The differences

| Aspect | Real Bundesliga Match Facts | Matchday in the Cloud | Why the difference |
|---|---|---|---|
| Input data | Optical tracking (player and ball positions) plus curated events and metadata, live | StatsBomb open event data, replayed; synthetic tracking frames for the load test (Phase 6) | Tracking data is not public. Event data proves the pattern, not the scale |
| Volume | 3.6 million+ events per match | 4,159 events per match | Positions many times per second vs one event every 1.4 s on average |
| Start of a match | EventBridge Scheduler + Lambda check the fixture list and start ECS tasks | You run `make matchday-up` and `make replay` | No live fixtures; replays are on demand |
| Ingestion | Fargate container with a WebSocket to the source; API Gateway + Lambda for metadata | Step Functions match clock calls a Lambda publisher once per match minute | The source is a file, so a clock has to create the "live" rhythm |
| Event bus | Amazon MSK (Kafka) cluster | Kinesis Data Streams, 1 provisioned shard, per session | MSK bills per broker-hour; one shard costs $0.018 per hour and is deleted after use |
| Ordering | Kafka partitions | Partition key `matchId` (one shard), `seq` in every event | Same idea: one match, one ordered partition |
| Match Fact logic | 15 stateful Fargate containers per match, one per statistic | One Lambda processor; state in DynamoDB, written in idempotent transactions | Lambda is stateless, so the state moves to DynamoDB; a conditional transaction makes a replayed event a no-op |
| Failures | Not described in the article | Partial batch failures, bisect, 3 retries, then a pointer to the record in an SQS DLQ | One bad record must not stop the match for everybody |
| Machine learning | Models on SageMaker endpoints | Logistic-regression xG as coefficients in a JSON file, computed in Lambda (Phase 4) | A real-time endpoint bills per hour; a few coefficients need no endpoint |
| Results out | Back to the DFL data source, then broadcasters, app, website | AppSync Events WebSocket to a static fan page on CloudFront, catch-up endpoint for late joiners | Results go straight to the fans, no distribution partner |
| Storage | S3 archive, DynamoDB tables, Aurora Serverless for BI | Firehose to an S3 archive, Glue table with partition projection, Athena; DynamoDB match state | Athena queries the archive in place; no database to run |
| Observability | Datadog logs and tracing | CloudWatch Logs, Powertools metrics, X-Ray traces | Built into AWS, free at this scale |
| Cost model | Optimised for match days (the article cites a 99.9% saving from Fargate vs fixed servers) | Under $5 a month idle; about 2–4 cents per replay session ([costs.md](costs.md)) | The hourly part exists only during a session |

The short version: the real system is **container-centric and stateful** around a Kafka bus, because
it processes millions of positions per match with ML models. This project is **function-centric and
stateless**: a managed stream, functions and a database. That is enough for event data, and Phase 6
measures where it stops scaling.
