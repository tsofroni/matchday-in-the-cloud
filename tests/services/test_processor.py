"""Processor Lambda: idempotent match state, goals on EventBridge, poisoned records (moto)."""

import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import boto3
import pytest
from aws_lambda_powertools.utilities.batch.exceptions import BatchProcessingError
from moto import mock_aws

from services.common.envelope import Envelope
from services.processor import handler
from services.processor.handler import Processor
from services.processor.state import MatchStateStore, from_dynamo

REGION = "eu-central-1"
BUCKET = "match-bucket"
TABLE = "matchday-match-state"
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "match_small.json"
MATCH_ID = "3895232"
NOW = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)


@dataclass
class FakeContext:
    function_name: str = "matchday-processor"
    memory_limit_in_mb: int = 256
    invoked_function_arn: str = f"arn:aws:lambda:{REGION}:123456789012:function:matchday-processor"
    aws_request_id: str = "test-request-id"


class FakeEvents:
    """Records PutEvents entries; can be told to reject the next N calls."""

    def __init__(self):
        self.entries: list[dict] = []
        self.reject = 0

    def put_events(self, Entries):
        if self.reject:
            self.reject -= 1
            return {"FailedEntryCount": 1, "Entries": [{"ErrorCode": "InternalFailure"}]}
        self.entries.extend(Entries)
        return {"FailedEntryCount": 0, "Entries": [{"EventId": "x"} for _ in Entries]}

    def goals(self) -> list[dict]:
        return [json.loads(entry["Detail"]) for entry in self.entries]


def fixture_envelopes() -> list[Envelope]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return [Envelope.from_dict(item) for item in data["events"]]


def kinesis_record(data: bytes, sequence: int) -> dict:
    return {
        "eventSource": "aws:kinesis",
        "eventVersion": "1.0",
        "eventID": f"shardId-000000000000:{sequence}",
        "eventName": "aws:kinesis:record",
        "awsRegion": REGION,
        "eventSourceARN": f"arn:aws:kinesis:{REGION}:123456789012:stream/matchday-events",
        "kinesis": {
            "kinesisSchemaVersion": "1.0",
            "partitionKey": MATCH_ID,
            "sequenceNumber": str(sequence),
            "data": base64.b64encode(data).decode(),
            "approximateArrivalTimestamp": 1767182400.0,
        },
    }


def batch(payloads: list[bytes], first_sequence: int = 1000) -> dict:
    return {"Records": [kinesis_record(p, first_sequence + i) for i, p in enumerate(payloads)]}


def envelope_bytes(envelope: Envelope) -> bytes:
    return (envelope.to_json() + "\n").encode()


def batches_of(envelopes: list[Envelope], size: int = 10) -> list[dict]:
    payloads = [envelope_bytes(e) for e in envelopes]
    return [batch(payloads[i : i + size], 1000 + i) for i in range(0, len(payloads), size)]


@pytest.fixture
def aws():
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        s3.put_object(Bucket=BUCKET, Key=f"matches/{MATCH_ID}.json", Body=FIXTURE.read_bytes())
        dynamodb = boto3.client("dynamodb", region_name=REGION)
        dynamodb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield s3, dynamodb


@pytest.fixture
def events():
    return FakeEvents()


@pytest.fixture
def processor(aws, events):
    s3, dynamodb = aws
    return Processor(
        store=MatchStateStore(dynamodb, TABLE),
        s3=s3,
        events=events,
        bucket=BUCKET,
        now=lambda: NOW,
    )


def run_match(processor: Processor, envelopes: list[Envelope]) -> list[dict]:
    return [processor.process(b, FakeContext()) for b in batches_of(envelopes)]


def all_items(dynamodb) -> list[dict]:
    items = dynamodb.scan(TableName=TABLE)["Items"]
    return sorted(items, key=lambda item: item["sk"]["S"])


def test_full_match_gives_the_official_score_and_counts(processor):
    responses = run_match(processor, fixture_envelopes())
    assert all(r == {"batchItemFailures": []} for r in responses)

    state = processor.store.read_state(MATCH_ID)
    assert (state["homeTeam"], state["awayTeam"]) == ("Bayer Leverkusen", "Bayern Munich")
    assert (state["homeGoals"], state.get("awayGoals", 0)) == (3, 0)
    envelopes = fixture_envelopes()
    shots = {"Bayer Leverkusen": 0, "Bayern Munich": 0}
    for e in envelopes:
        if e.type == "Shot":
            shots[e.team] += 1
    assert state["homeShots"] == shots["Bayer Leverkusen"]
    assert state["awayShots"] == shots["Bayern Munich"]
    assert state["homeShotsOnTarget"] >= state["homeGoals"]
    assert state["status"] == "Full time"
    last = max(envelopes, key=lambda e: e.seq)
    assert (state["lastSeq"], state["matchClock"], state["period"]) == (
        last.seq,
        last.match_clock,
        last.period,
    )
    assert state["keyEvents"] == len(envelopes)  # the fixture holds only key events


def test_replaying_the_same_match_twice_gives_the_same_final_state(processor, aws, events):
    _, dynamodb = aws
    envelopes = fixture_envelopes()
    run_match(processor, envelopes)
    first = all_items(dynamodb)

    run_match(processor, envelopes)
    assert all_items(dynamodb) == first
    assert processor.stats.duplicates > 0
    # Three goals in total, each announced exactly once across both replays.
    assert [g["score"] for g in events.goals()] == [
        {"home": 1, "away": 0},
        {"home": 2, "away": 0},
        {"home": 3, "away": 0},
    ]


def test_every_shot_carries_xg_and_state_keeps_the_totals(processor, aws):
    _, dynamodb = aws
    run_match(processor, fixture_envelopes())
    shots = [item for item in map(from_dynamo, all_items(dynamodb)) if item.get("type") == "Shot"]
    assert shots and all(0 < shot["xg"] < 1 for shot in shots)
    state = processor.store.read_state(MATCH_ID)
    for side in ("home", "away"):
        expected = sum(shot["xg"] for shot in shots if shot["side"] == side)
        assert state[f"{side}Xg"] == pytest.approx(expected, abs=1e-9)
    # Leverkusen won 3-0 on about 1 xG: both models agree it was a finishing masterclass.
    assert 0.5 < state["homeXg"] < 2.0


def test_goal_event_carries_the_xg_of_the_goal(processor, events):
    run_match(processor, fixture_envelopes())
    first = events.goals()[0]
    assert first["matchClock"] == "17:35"
    assert 0 < first["xg"] < 1
    assert first["xgText"] == f"xG {first['xg']:.2f}"


def test_goal_event_carries_who_when_and_the_score(processor, events):
    run_match(processor, fixture_envelopes())
    first_goal = events.entries[0]
    assert first_goal["Source"] == "matchday.processor"
    assert first_goal["DetailType"] == "MatchGoal"
    assert first_goal["EventBusName"] == "default"
    detail = events.goals()[0]
    assert detail["matchId"] == MATCH_ID
    assert detail["team"] == "Bayer Leverkusen"
    assert detail["side"] == "home"
    assert detail["homeTeam"] == "Bayer Leverkusen"
    assert detail["ownGoal"] is False
    assert detail["processedAt"] == "2026-12-31T12:00:00.000Z"


def test_goal_is_announced_again_if_eventbridge_failed_the_first_time(processor, events):
    goal = next(e for e in fixture_envelopes() if e.details.get("outcome") == "Goal")
    events.reject = 1
    # The transaction committed, the announcement failed. A batch in which every record failed
    # makes the whole invocation fail, so Lambda retries it.
    with pytest.raises(BatchProcessingError):
        processor.process(batch([envelope_bytes(goal)]), FakeContext())
    assert events.entries == []

    # The retry finds a duplicate without goalPublished and sends it, once.
    assert processor.process(batch([envelope_bytes(goal)]), FakeContext()) == {
        "batchItemFailures": []
    }
    assert len(events.entries) == 1
    processor.process(batch([envelope_bytes(goal)]), FakeContext())
    assert len(events.entries) == 1
    assert processor.store.read_state(MATCH_ID)["homeGoals"] == 1


def test_poisoned_record_is_reported_and_the_rest_of_the_batch_is_applied(processor):
    envelopes = fixture_envelopes()[:6]
    payloads = [envelope_bytes(e) for e in envelopes]
    payloads.insert(3, b'{"matchId": "3895232", "hello": "not an envelope"}')
    payloads.insert(5, b"\xff\xfe not even utf-8")
    response = processor.process(batch(payloads), FakeContext())
    assert response == {
        "batchItemFailures": [{"itemIdentifier": "1003"}, {"itemIdentifier": "1005"}]
    }
    assert processor.stats.processed == 6
    assert processor.store.read_state(MATCH_ID)["keyEvents"] == 6


def test_unknown_match_fails_only_that_record(processor):
    envelopes = fixture_envelopes()[:2]
    stranger = Envelope.from_dict({**envelopes[0].to_dict(), "matchId": "999", "eventId": "z"})
    response = processor.process(
        batch(
            [envelope_bytes(envelopes[0]), envelope_bytes(stranger), envelope_bytes(envelopes[1])]
        ),
        FakeContext(),
    )
    assert response == {"batchItemFailures": [{"itemIdentifier": "1001"}]}


def test_clock_never_moves_backwards(processor):
    envelopes = sorted(fixture_envelopes(), key=lambda e: e.seq)
    processor.process(batch([envelope_bytes(envelopes[-1])]), FakeContext())
    processor.process(batch([envelope_bytes(envelopes[0])]), FakeContext())
    state = processor.store.read_state(MATCH_ID)
    assert state["lastSeq"] == envelopes[-1].seq
    assert state["matchClock"] == envelopes[-1].match_clock


def test_last_events_are_newest_first(processor):
    run_match(processor, fixture_envelopes())
    last = processor.store.last_events(MATCH_ID, limit=5)
    seqs = [item["seq"] for item in last]
    assert seqs == sorted(seqs, reverse=True)
    assert len(seqs) == 5


def test_lambda_handler_builds_clients_from_the_environment(aws, monkeypatch, events):
    monkeypatch.setenv("TABLE_NAME", TABLE)
    monkeypatch.setenv("MATCH_BUCKET", BUCKET)
    monkeypatch.setattr(handler, "_processor", None)
    built = handler.build_processor()
    built.events = events
    monkeypatch.setattr(handler, "build_processor", lambda: built)
    goal = next(e for e in fixture_envelopes() if e.details.get("outcome") == "Goal")
    response = handler.lambda_handler(batch([envelope_bytes(goal)]), FakeContext())
    assert response == {"batchItemFailures": []}
    assert len(events.entries) == 1


def emitted_metrics(output: str) -> dict:
    """Metric values from the EMF lines Powertools printed to stdout."""
    values = {}
    for line in output.splitlines():
        if '"_aws"' in line:
            document = json.loads(line)
            for spec in document["_aws"]["CloudWatchMetrics"][0]["Metrics"]:
                values[spec["Name"]] = document[spec["Name"]]
    return values


def test_a_batch_in_which_every_record_failed_is_still_counted(aws, monkeypatch, capsys):
    # Found in the cloud: the isolated poisoned record failed 4 invocations, RecordsFailed said 0.
    monkeypatch.setenv("TABLE_NAME", TABLE)
    monkeypatch.setenv("MATCH_BUCKET", BUCKET)
    monkeypatch.setattr(handler, "_processor", None)
    poison = b'{"matchId": "3895232", "hello": "I am not an event envelope"}'
    with pytest.raises(BatchProcessingError):
        handler.lambda_handler(batch([poison]), FakeContext())
    assert emitted_metrics(capsys.readouterr().out)["RecordsFailed"] == [1.0]


class FakeLive:
    """Stands in for LivePublisher: keeps the messages, can be told to fail."""

    enabled = True

    def __init__(self):
        self.messages: list[tuple[str, dict]] = []
        self.fail = False

    def publish(self, channel, message):
        if self.fail:
            raise RuntimeError("AppSync unavailable")
        self.messages.append((channel, json.loads(json.dumps(message))))
        return True


@pytest.fixture
def live_processor(processor):
    processor.live = FakeLive()
    return processor


def stamped(envelopes: list[Envelope], emitted: str = "2026-12-31T11:59:59.200Z") -> list[Envelope]:
    return [e.with_emitted_at(emitted) for e in envelopes]


def test_one_live_message_per_batch_with_state_and_the_batch_key_events(live_processor):
    envelopes = fixture_envelopes()
    batches = batches_of(envelopes)
    for b in batches:
        live_processor.process(b, FakeContext())
    messages = live_processor.live.messages
    assert len(messages) == len(batches)
    assert {channel for channel, _ in messages} == {f"/matches/{MATCH_ID}"}
    last = messages[-1][1]
    assert last["type"] == "update"
    assert last["state"]["home"]["goals"] == 3
    assert last["state"]["status"] == "Full time"
    assert last["state"]["keyEvents"] == len(envelopes)
    sent = [event["eventId"] for _, message in messages for event in message["events"]]
    assert sent == [e.event_id for e in envelopes]


def test_a_replayed_batch_is_published_again_for_the_page_to_dedupe(live_processor):
    first = batch([envelope_bytes(e) for e in fixture_envelopes()[:3]])
    live_processor.process(first, FakeContext())
    live_processor.process(first, FakeContext())
    one, two = (message for _, message in live_processor.live.messages)
    assert one["events"] == two["events"]
    assert one["state"] == two["state"]


def test_a_failed_live_message_does_not_fail_the_batch(live_processor):
    live_processor.live.fail = True
    response = live_processor.process(
        batch([envelope_bytes(e) for e in fixture_envelopes()[:3]]), FakeContext()
    )
    assert response == {"batchItemFailures": []}
    assert live_processor.stats.live_failed == 1
    assert live_processor.store.read_state(MATCH_ID)["keyEvents"] == 3


def test_publish_lag_is_measured_from_the_earliest_emit_in_the_batch(live_processor):
    live_processor.process(
        batch([envelope_bytes(e) for e in stamped(fixture_envelopes()[:3])]), FakeContext()
    )
    assert live_processor.stats.max_publish_lag_ms == 800.0  # 11:59:59.200 -> 12:00:00.000


def test_live_metrics_are_emitted(aws, monkeypatch, capsys):
    monkeypatch.setenv("TABLE_NAME", TABLE)
    monkeypatch.setenv("MATCH_BUCKET", BUCKET)
    monkeypatch.setattr(handler, "_processor", None)
    built = handler.build_processor()
    built.live = FakeLive()
    built.now = lambda: NOW
    monkeypatch.setattr(handler, "build_processor", lambda: built)
    handler.lambda_handler(
        batch([envelope_bytes(e) for e in stamped(fixture_envelopes()[:2])]), FakeContext()
    )
    values = emitted_metrics(capsys.readouterr().out)
    assert values["LivePublished"] == [1.0]
    assert values["PublishFailed"] == [0.0]
    assert values["EmitToPublishMs"] == [800.0]


# --- Phase 6: tracking frames are counted and timed, nothing else ---


def tracking_frames(count: int, match_id: str = "load-01") -> list[Envelope]:
    from services.common.tracking import TrackingMatch

    match = TrackingMatch(match_id, seed=3)
    return stamped([match.next_frame() for _ in range(count)])


def test_tracking_frames_need_no_header_and_write_nothing(aws, events):
    s3, dynamodb = aws
    live = FakeLive()
    processor = Processor(
        store=MatchStateStore(dynamodb, TABLE),
        s3=s3,  # has no matches/load-01.json: the frames must not ask for it
        events=events,
        bucket=BUCKET,
        now=lambda: NOW,
        live=live,
    )
    response = processor.process(batch([envelope_bytes(f) for f in tracking_frames(50)]), None)
    assert response == {"batchItemFailures": []}
    assert processor.stats.tracking_frames == 50
    assert processor.stats.max_tracking_lag_ms == 800.0
    assert dynamodb.scan(TableName=TABLE)["Items"] == []
    assert live.messages == []
    assert events.entries == []


def test_a_mixed_batch_still_applies_the_key_events(processor):
    goal = next(e for e in fixture_envelopes() if e.details.get("outcome") == "Goal")
    payloads = [envelope_bytes(f) for f in tracking_frames(5)] + [envelope_bytes(goal)]
    response = processor.process(batch(payloads), FakeContext())
    assert response == {"batchItemFailures": []}
    assert processor.stats.tracking_frames == 5
    assert processor.stats.processed == 1
    assert processor.stats.goals_published == 1


def test_tracking_metrics_are_emitted(aws, monkeypatch, capsys):
    monkeypatch.setenv("TABLE_NAME", TABLE)
    monkeypatch.setenv("MATCH_BUCKET", BUCKET)
    monkeypatch.setattr(handler, "_processor", None)
    built = handler.build_processor()
    built.now = lambda: NOW
    monkeypatch.setattr(handler, "build_processor", lambda: built)
    handler.lambda_handler(batch([envelope_bytes(f) for f in tracking_frames(3)]), FakeContext())
    values = emitted_metrics(capsys.readouterr().out)
    assert values["TrackingFrames"] == [3.0]
    assert values["TrackingLagMs"] == [800.0]
    assert "EmitToProcessMs" not in values  # the replay metric stays clean
