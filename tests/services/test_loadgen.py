"""Load generator: offered vs accepted records, throttles counted and never retried."""

import json

import pytest

from services.common.envelope import Envelope
from services.loadgen import handler
from services.loadgen.handler import (
    THROTTLED,
    LoadRequestError,
    Step,
    build_templates,
    parse_step,
    run_step,
)

TEMPLATES = build_templates(seconds=2)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class FakeKinesis:
    """Accepts up to `capacity` records per call; the rest come back throttled."""

    def __init__(self, capacity=None, fail_calls=0):
        self.capacity = capacity
        self.fail_calls = fail_calls
        self.calls = []

    def put_records(self, StreamName, Records):
        self.calls.append(Records)
        if self.fail_calls:
            self.fail_calls -= 1
            raise RuntimeError("connection reset")
        results = []
        for index, _ in enumerate(Records):
            if self.capacity is not None and index >= self.capacity:
                results.append({"ErrorCode": THROTTLED, "ErrorMessage": "Rate exceeded"})
            else:
                results.append({"SequenceNumber": str(index), "ShardId": "shardId-000000000000"})
        failed = sum(1 for r in results if "ErrorCode" in r)
        return {"FailedRecordCount": failed, "Records": results}


def run(step, kinesis):
    clock = FakeClock()
    return run_step(
        step,
        kinesis=kinesis,
        stream_name="matchday-events",
        templates=TEMPLATES,
        clock=clock,
        sleep=clock.sleep,
        now=lambda: "2027-01-02T12:00:00.000Z",
    )


def test_two_matches_for_three_seconds_offer_150_records():
    kinesis = FakeKinesis()
    result = run(Step(matches=2, seconds=3), kinesis)
    assert result["targetRecordsPerSecond"] == 50
    assert result["offeredRecords"] == result["acceptedRecords"] == 150
    assert result["throttledRecords"] == 0
    assert result["offeredRecordsPerSecond"] == 50.0
    assert result["lateTicks"] == 0
    assert 450 < result["avgRecordBytes"] < 700


def test_records_are_valid_tracking_envelopes_with_one_key_per_match():
    kinesis = FakeKinesis()
    run(Step(matches=3, seconds=1), kinesis)
    records = [r for call in kinesis.calls for r in call]
    assert {r["PartitionKey"] for r in records} == {"load-01", "load-02", "load-03"}
    envelopes = [Envelope.from_json(r["Data"].decode()) for r in records]
    assert all(e.type == "Tracking" and e.emitted_at for e in envelopes)
    assert all(e.match_id == r["PartitionKey"] for e, r in zip(envelopes, records, strict=True))
    assert len({e.event_id for e in envelopes}) == len(envelopes)


def test_throttled_records_are_counted_and_not_retried():
    kinesis = FakeKinesis(capacity=3)  # each burst of 5 x 2 = 10 records: 7 throttled
    result = run(Step(matches=2, seconds=1), kinesis)
    assert result["offeredRecords"] == 50
    assert result["acceptedRecords"] == 15
    assert result["throttledRecords"] == 35
    assert result["putCalls"] == 5  # one call per burst, no retries


def test_a_failed_call_counts_its_records_as_failed():
    kinesis = FakeKinesis(fail_calls=1)
    result = run(Step(matches=1, seconds=1), kinesis)
    assert result["failedRecords"] == 5
    assert result["errors"] == {"RuntimeError": 1}
    assert result["acceptedRecords"] == 20


def test_calls_stay_within_500_records():
    kinesis = FakeKinesis()
    run(Step(matches=80, seconds=1), kinesis)  # 400 records per burst
    assert max(len(call) for call in kinesis.calls) <= 500


@pytest.mark.parametrize(
    "event",
    [
        None,
        {},
        {"matches": 0, "seconds": 10},
        {"matches": 81, "seconds": 10},
        {"matches": 5, "seconds": 91},
        {"matches": True, "seconds": 10},
        {"matches": "5", "seconds": 5},
    ],
)
def test_bad_steps_are_refused(event):
    with pytest.raises(LoadRequestError):
        parse_step(event)


def test_handler_reports_and_emits_metrics(monkeypatch, capsys):
    kinesis = FakeKinesis()
    monkeypatch.setenv("STREAM_NAME", "matchday-events")
    monkeypatch.setattr(handler.boto3, "client", lambda *a, **k: kinesis)
    monkeypatch.setattr(handler, "_templates", TEMPLATES)
    clock = FakeClock()
    monkeypatch.setattr(handler.time, "monotonic", clock)
    monkeypatch.setattr(handler.time, "sleep", clock.sleep)

    class Context:
        function_name = "matchday-loadgen"
        memory_limit_in_mb = 1024
        invoked_function_arn = "arn:aws:lambda:eu-central-1:123456789012:function:matchday-loadgen"
        aws_request_id = "req"

    summary = handler.lambda_handler({"matches": 1, "seconds": 1}, Context())
    assert summary["acceptedRecords"] == 25
    emf = [json.loads(line) for line in capsys.readouterr().out.splitlines() if '"_aws"' in line]
    assert emf and emf[0]["LoadAccepted"] == [25.0]
