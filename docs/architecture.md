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

Solid lines are built and tested (Phases 0–2); dashed lines are planned (Phases 3–5,
[docs/plan.md](plan.md)). The orange box is **MatchdayStack**, the only part billed per hour: it is
deployed for a replay session and destroyed afterwards. Everything else is **CoreStack**, which costs
nothing while idle ([ADR 0001](adr/0001-two-stacks-and-cost-guardrails.md),
[ADR 0003](adr/0003-match-clock-and-stream.md)).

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
    fh["Firehose (Phase 3)"]
  end
  subgraph core2["CoreStack: processing and fan page (planned)"]
    proc["Lambda processor + xG<br/>(Phases 3-4)"]
    ddb[("DynamoDB match state")]
    eb["EventBridge goal events"]
    sqs["SQS failed records"]
    arch[("S3 archive + Athena")]
    appsync["AppSync Events"]
    catch["Catch-up Lambda URL"]
    cdn["CloudFront + WAF + S3"]
  end
  fans(["Fans in the browser"])

  gen -- "upload" --> bucket
  gen -- "start execution" --> clock
  clock -- "every match minute" --> pub
  bucket -- "read once" --> pub
  pub -- "put_records" --> kds
  kds -- "GetRecords" --> tail
  kds -.-> proc
  proc -.-> ddb
  proc -.-> eb
  proc -.-> sqs
  proc -.-> appsync -.-> fans
  kds -.-> fh -.-> arch
  ddb -.-> catch -.-> cdn -.-> fans
```

## 3. The differences

| Aspect | Real Bundesliga Match Facts | Matchday in the Cloud | Why the difference |
|---|---|---|---|
| Input data | Optical tracking (player and ball positions) plus curated events and metadata, live | StatsBomb open event data, replayed; no tracking data | Tracking data is not public. Event data proves the pattern, not the scale |
| Volume | 3.6 million+ events per match | 4,159 events per match | Positions many times per second vs one event every 1.4 s on average |
| Start of a match | EventBridge Scheduler + Lambda check the fixture list and start ECS tasks | You run `make matchday-up` and `make replay` | No live fixtures; replays are on demand |
| Ingestion | Fargate container with a WebSocket to the source; API Gateway + Lambda for metadata | Step Functions match clock calls a Lambda publisher once per match minute | The source is a file, so a clock has to create the "live" rhythm |
| Event bus | Amazon MSK (Kafka) cluster | Kinesis Data Streams, 1 provisioned shard, per session | MSK bills per broker-hour; one shard costs $0.018 per hour and is deleted after use |
| Ordering | Kafka partitions | Partition key `matchId` (one shard), `seq` in every event | Same idea: one match, one ordered partition |
| Match Fact logic | 15 stateful Fargate containers per match, one per statistic | One Lambda processor; state in DynamoDB (Phase 3) | Lambda is stateless, so the state moves to DynamoDB, with idempotent writes |
| Machine learning | Models on SageMaker endpoints | Logistic-regression xG as coefficients in a JSON file, computed in Lambda (Phase 4) | A real-time endpoint bills per hour; a few coefficients need no endpoint |
| Results out | Back to the DFL data source, then broadcasters, app, website | AppSync Events WebSocket to a static fan page, catch-up endpoint for late joiners (Phase 5) | Results go straight to the fans, no distribution partner |
| Storage | S3 archive, DynamoDB tables, Aurora Serverless for BI | S3 archive + Athena (Phase 3), DynamoDB match state | Athena queries the archive in place; no database to run |
| Observability | Datadog logs and tracing | CloudWatch Logs, Powertools metrics, X-Ray traces | Built into AWS, free at this scale |
| Cost model | Optimised for match days (the article cites a 99.9% saving from Fargate vs fixed servers) | Under $5 a month idle; about $0.02 per replay session | The hourly part exists only during a session |

The short version: the real system is **container-centric and stateful** around a Kafka bus, because
it processes millions of positions per match with ML models. This project is **function-centric and
stateless**: a managed stream, functions and a database. That is enough for event data, and Phase 6
measures where it stops scaling.
