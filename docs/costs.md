# What does one replayed match cost?

Phase 6 question: **what does one replayed match cost, in cents?** Two answers, so each checks the other:

1. **Bottom-up:** usage per replay × eu-central-1 list prices.
2. **Measured:** Cost Explorer for a day with one clean replay session and nothing else (`make cost DAY=...`).

Prices are list prices for **eu-central-1 (Frankfurt)** from the AWS Price List API, read on
**2 January 2027** (offer files published between September and December 2026). Bedrock model prices
are from third-party listings of the Bedrock price, which AWS does not publish in the Price List API;
check [aws.amazon.com/bedrock/pricing](https://aws.amazon.com/bedrock/pricing/) before quoting them.
Free tiers are left out unless a line says so: the account has them, but a reader may not.

## 1. Bottom-up, one replay session

A session as run in Phases 3 to 5: deploy MatchdayStack, one replay at 10x (about 11 minutes,
4,159 events), two browsers watching, tear down. **The stream exists for about one hour.**

| Service | Usage per session | Price (eu-central-1) | Cost |
|---|---|---:|---:|
| **Kinesis shard-hour** | 1 shard × 1 h | $0.018 per shard-hour | **$0.0180** |
| Kinesis PUT payload units | 4,159 records (each under 25 KB = 1 unit) | $0.0175 per million | $0.0001 |
| Step Functions (Standard) | ~300 state transitions | $0.025 per 1,000 (first 4,000 a month free) | $0.0075 ($0 in the free tier) |
| Lambda requests | ~250 (publisher ~100, processor ~100, catch-up, commentary) | $0.20 per million | $0.0001 |
| Lambda compute (arm64) | ~25 GB-seconds | $0.0000133334 per GB-second | $0.0003 |
| DynamoDB writes | ~300 write request units | $0.7625 per million | $0.0002 |
| DynamoDB reads | a few hundred read request units | $0.1525 per million | < $0.0001 |
| EventBridge | 3 goal events | $1.00 per million | < $0.0001 |
| AppSync Events | ~300 operations (101 publishes, delivered to 2 browsers), ~30 connection minutes | $1.00 per million operations; $0.08 per million connection minutes | $0.0003 |
| Firehose | ~1 MB from the stream | $0.033 per GB | < $0.0001 |
| S3 and Athena | ~1 MB stored; a query scans at least 10 MB | $5 per TB scanned | < $0.0001 |
| CloudWatch custom metrics | ~15 metrics get data in the hour (EMF) | $0.30 per metric-month, billed by the hour (~$0.0004 per metric-hour; 10 metrics free) | ~$0.006 |
| CloudWatch Logs | a few MB of Lambda logs | $0.63 per GB ingested | ~$0.002 |
| Bedrock, Claude Haiku 5.5 | 3 goals × ~400 input and up to ~400 output tokens | ~$0.11 / $0.55 per million (regional) | ~$0.0008 |
| CloudFront + WAF | page views | flat-rate Free plan | $0 |
| **Total** | | | **≈ $0.035, about 3.5 cents** |

Without the free tiers it is about **3.5 cents**; with them (Step Functions, Lambda, 10 metrics) about
**2.3 cents**. **Half of it is the Kinesis shard-hour**, which bills whether or not a record flows.
A second replay in the same hour adds well under 2 cents.

What stands out:

- **Idle time, not traffic, is the cost.** The stream costs the same for an hour with no records.
  Forgotten for a month: $13 (ADR 0001).
- **Step Functions is the largest per-event cost.** One transition per match minute is cheap here;
  one transition per *event* would cost 14 times as much.
- **Metrics are the hidden line.** Custom metrics bill per metric per hour in which they receive data,
  so every new metric name or dimension value costs about $0.0004 an hour. That is why the load
  generator has no per-step dimension.
- **The model is the cheapest part.** Three sentences from Haiku cost less than the log lines around them.

## 2. Measured with Cost Explorer

`make cost DAY=YYYY-MM-DD` makes two Cost Explorer calls ($0.01 each): costs by service for the
`project=matchday` tag and for the whole account, **credits and refunds excluded** (so the account's
credits don't turn everything into $0.00). Untagged usage, for example CloudWatch metrics, appears only
in the account column.

Cost Explorer data lags by up to 24 hours, and the smallest unit is a day. So the measured day must
have **exactly one replay session and no other Matchday session**.

| Day | What ran | Project tag | Account | Notes |
|---|---|---:|---:|---|
| 2027-01-01 | Phase 3, 4 and 5 sessions (several replays) | *pending* | *pending* | closes the open figure from Phase 5 |
| *pending* | One clean replay session (Phase 6 Part B) | *pending* | *pending* | the "cents per match" answer |
| *pending* | Load test and Fargate session (Parts C and D) | *pending* | *pending* | |

### Answer

*Pending*: "One replayed match costs … cents, measured; the bottom-up estimate was 3.5 cents."

## 3. What the Phase 6 extras cost

| Item | Usage | Cost |
|---|---|---:|
| Load test, producer | 7 steps, 156 match-minutes of tracking = 234,000 records; loadgen 1 GB × ~420 s | ~$0.004 PUT units + ~$0.006 Lambda |
| Load test, archive | ~133 MB through Firehose | ~$0.004 |
| Fargate consumer | 0.25 vCPU + 0.5 GB arm64 + public IPv4, ~1 h | ~$0.016 |
| Cost Explorer | 2 calls per `make cost` | $0.02 |

A whole load-test session, including one hour of the stream, stays under 10 cents.
