# Load test: where does one shard break?

Phase 6 question: **at what event rate does the 1-shard design break?** Design and reasons:
[ADR 0007](adr/0007-load-test-and-fargate.md). How to run it: [setup guide, Phase 6](setup-guide.md#phase-6--limits-costs-and-lessons).

## The load

- Synthetic tracking data: 22 players and the ball, **25 frames a second per match**
  (`services/common/tracking.py`, preview with `make tracking`).
- One frame = one Kinesis record ≈ **570 bytes**. One match = 25 records/s ≈ 14 KB/s.
- Partition keys `load-01` … `load-NN`, all on the one shard.
- `make load-test STEPS=1,5,10,20,30,40,50 STEP_SECONDS=60` runs one step per Lambda invocation
  (`matchday-loadgen`), 20 s apart. Each step sends `matches × 25` records a second for 60 s.
  Throttled records are counted, not retried.

| Step (matches) | Target records/s | Target KB/s | Share of the 1,000 records/s limit |
|---:|---:|---:|---:|
| 1 | 25 | 14 | 3% |
| 5 | 125 | 71 | 13% |
| 10 | 250 | 143 | 25% |
| 20 | 500 | 285 | 50% |
| 30 | 750 | 428 | 75% |
| 40 | 1,000 | 570 | 100% |
| 50 | 1,250 | 713 | 125% |

## The limits being tested

| Limit | Value | Where it shows |
|---|---|---|
| Shard writes | 1,000 records/s or 1 MB/s | `WriteProvisionedThroughputExceeded`, loadgen `throttledRecords` |
| Shard reads | 2 MB/s and 5 `GetRecords` calls/s, shared by all consumers (processor mapping, Firehose, Fargate) | `ReadProvisionedThroughputExceeded`, Fargate `ReadThrottled` |
| Lambda consumer | one invocation at a time per shard (parallelization factor 1), up to 100 records per batch | `IteratorAge` growing, `TrackingFrames` per second flat below the offered rate |
| Fargate consumer | one task, one `GetRecords` loop, up to 10,000 records per call | `MillisBehindLatest` growing |

## What counts as "breaks"

A step breaks the design when **either**:

1. the shard throttles writes: accepted < offered; **or**
2. a consumer is **more than 10 s behind at the end of the step and still falling behind**
   (Lambda `IteratorAge`, Fargate `MillisBehindLatest`).

The break rate is the last step that passes both, in records per second.

## Expectation (before the run)

- Writes should throttle between 40 and 50 matches (1,000 records/s at about 570 KB/s: the record
  limit, not the byte limit).
- The Lambda consumer may break earlier: it works through batches of at most 100 records, one
  invocation after the other. If it does, a second run with `BATCH_SIZE=1000` shows how far the
  batch size moves it.
- The Fargate consumer reads up to 10,000 records per call and should keep up until the shard itself
  throttles.

The run decides; this section stays as written so the post can compare.

## Results

Run on: *pending*. Numbers from `make load-test` (producer side) and `make load-report` (per minute).

### Run 1: Lambda consumer (processor mapping, batch size 100, window 1 s)

| Matches | Offered rec/s | Accepted rec/s | Throttled | Put p95 ms | Lambda frames/s | Iterator age at end | Verdict |
|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | | | | | | | |
| 5 | | | | | | | |
| 10 | | | | | | | |
| 20 | | | | | | | |
| 30 | | | | | | | |
| 40 | | | | | | | |
| 50 | | | | | | | |

### Run 2: Fargate consumer (processor paused)

| Matches | Offered rec/s | Accepted rec/s | Throttled | Fargate frames/s | Behind at end | Read throttled | Verdict |
|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | | | | | | | |
| 5 | | | | | | | |
| 10 | | | | | | | |
| 20 | | | | | | | |
| 30 | | | | | | | |
| 40 | | | | | | | |
| 50 | | | | | | | |

### Answer

*Pending*: "The 1-shard design breaks at … records/s (… matches of tracking data), on the … side."

## Context for the numbers

- A real match feed has about 3.6 million tracking records: 90 minutes × 60 s × 25 frames × ~27 objects
  if each object were its own record. One frame per record, as here, is already a 23-fold saving.
- One Bundesliga matchday has 9 matches, so about 225 frames a second.
