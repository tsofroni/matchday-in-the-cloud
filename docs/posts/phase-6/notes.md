# Phase 6 post notes: "Where serverless stops"

Raw material for the series finale. Nothing is published while building. The three "done when" answers
come from your runs (setup guide, Phase 6, Parts B to D) and go into the tables below, then into
[load-test.md](../../load-test.md), [costs.md](../../costs.md) and
[serverless-vs-production.md](../../serverless-vs-production.md).

## Story beats

1. **The honest question.** Five phases proved the pattern with 3,400 events per match. The real feed
   is tracking data: 22 players and the ball, 25 times a second, over 3.6 million positions a match.
   How far does the same design go?
2. **Faking the real feed.** A synthetic tracking generator: players drift around their positions, the
   ball moves between them, sometimes in the air. One frame = one Kinesis record of about 570 bytes =
   25 records a second per match.
3. **Load you can measure.** A Lambda sends 1, 5, 10 … 50 matches' worth of frames for a minute each,
   and **doesn't retry** throttled records. Offered vs accepted is the measurement; a polite, retrying
   producer just hides the limit as latency.
4. **The break.** The shard's record limit (1,000 a second) vs its byte limit (1 MB a second): small
   records hit the first long before the second. Where it broke, and which side broke first: writes,
   or a consumer falling behind. *(numbers)*
5. **Lambda vs a container, on the same shard.** The same load, once through the processor Lambda and
   once through a Fargate task that keeps the distance per player in memory. No Docker: the task runs
   the public Lambda Python image with its code passed as the command, in a VPC without a NAT gateway,
   for about 1.6 cents an hour. *(numbers)*
6. **The quota nobody mentions.** The usual fix for a slow Lambda consumer on one shard is a
   parallelization factor of up to 10. This account allows 10 concurrent Lambdas in total. A new
   account hits its Lambda quota before it hits Kinesis.
7. **What a match costs.** Bottom-up: about 3.5 cents per session, half of it the idle shard-hour.
   Measured: Cost Explorer for a day with one replay and nothing else. *(numbers)* The model writing
   goal commentary is the cheapest line on the bill.
8. **AI, with a short leash.** One sentence per goal from Claude Haiku on Bedrock, built only from the
   facts in the event, written once, labelled as AI, and never in the path of the goal or the email.
9. **Where serverless stops.** Event-shaped work stays serverless and costs nothing when no match is on.
   Stateful, high-frequency work (per-player state at 25 Hz) moves to Flink or containers. The verdict
   table from serverless-vs-production.md.
10. **The repo link.** Everything is reproducible from the setup guide with one AWS account and about
    a dollar.

## Checklist

- [ ] `make commentary-check` output (Part A)
- [ ] `make cost DAY=2027-01-01` totals (Part A), closes the Phase 5 open figure
- [ ] Fan page at full time with three AI commentary lines (Part B)
- [ ] `make cost` for the clean replay day (Part B, the next day)
- [ ] `make load-test` and `make load-report` tables, Lambda run (Part C)
- [ ] Optional: the `BATCH_SIZE=1000` run (Part C, step 5)
- [ ] `make load-test` and `make load-report` tables, Fargate run (Part D)
- [ ] Fargate task log lines with the distance leaders (Part D)
- [ ] Optional: Kinesis monitoring graph with *Write throughput exceeded*
- [ ] Optional: `make latency` with `BATCH_WINDOW=0` (Part E)
- [ ] Both stacks torn down: empty `list-streams` and `list-clusters`

## Numbers

| Question | Answer | Source |
|---|---|---|
| Break rate, write side | *pending* records/s at … matches | `make load-test` |
| Break rate, Lambda consumer | *pending* | `make load-report`, `λ age s` |
| Break rate, Fargate consumer | *pending* | `make load-report`, `F behind s` |
| One replayed match, measured | *pending* cents (project tag) / … (account) | `make cost DAY=...` |
| One replayed match, bottom-up | ~3.5 cents per session | docs/costs.md |
| 1 January (Phases 3 to 5) | *pending* | `make cost DAY=2027-01-01` |
| Emit → publish p95, batch window 0 | *pending* (was 2.15 s) | `make latency` |

## Observations

- The CloudFront security settings showed *Rate limiting: Enabled, Monitor mode* after the Phase 5 setup:
  monitor mode counts and blocks nothing. The setup guide now says to switch it to block.
