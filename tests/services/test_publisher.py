"""Publisher Lambda: minute buckets, the loop contract with the match clock, retries (moto)."""

import json
from dataclasses import dataclass
from pathlib import Path

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from services.common.envelope import Envelope
from services.publisher import handler

REGION = "eu-central-1"
BUCKET = "match-bucket"
STREAM = "matchday-events"
FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "match_small.json"
MATCH_ID = "3895232"


@dataclass
class FakeContext:
    function_name: str = "matchday-publisher"
    memory_limit_in_mb: int = 256
    invoked_function_arn: str = f"arn:aws:lambda:{REGION}:123456789012:function:matchday-publisher"
    aws_request_id: str = "test-request-id"


def fixture_events() -> list[Envelope]:
    data = json.loads(FIXTURE.read_text(encoding="utf-8"))
    return [Envelope.from_dict(item) for item in data["events"]]


@pytest.fixture(autouse=True)
def empty_cache():
    handler._minutes_cache.clear()
    yield
    handler._minutes_cache.clear()


@pytest.fixture
def aws(monkeypatch):
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        s3.put_object(Bucket=BUCKET, Key=f"matches/{MATCH_ID}.json", Body=FIXTURE.read_bytes())
        kinesis = boto3.client("kinesis", region_name=REGION)
        kinesis.create_stream(StreamName=STREAM, ShardCount=1)
        monkeypatch.setenv("MATCH_BUCKET", BUCKET)
        monkeypatch.setenv("STREAM_NAME", STREAM)
        yield kinesis


def read_stream(kinesis) -> list[dict]:
    shard_id = kinesis.list_shards(StreamName=STREAM)["Shards"][0]["ShardId"]
    iterator = kinesis.get_shard_iterator(
        StreamName=STREAM, ShardId=shard_id, ShardIteratorType="TRIM_HORIZON"
    )["ShardIterator"]
    return kinesis.get_records(ShardIterator=iterator, Limit=10000)["Records"]


# --- pure functions ---


@pytest.mark.parametrize(("speed", "seconds"), [(1, 60), (10, 6), (7, 9), (60, 1), (45, 1)])
def test_wait_seconds_are_whole_and_at_least_one(speed, seconds):
    assert handler.wait_seconds(speed) == seconds


def test_minutes_follow_the_replay_timeline():
    events = fixture_events()
    minutes = handler.group_by_minute(events)
    # 97.7 minutes of play: buckets 0..97, half-time skipped.
    assert len(minutes) == 98
    assert sum(len(m) for m in minutes) == len(events)
    assert [e.type for e in minutes[0][:2]] == ["Starting XI", "Starting XI"]
    goals = [i for i, m in enumerate(minutes) for e in m if e.details.get("outcome") == "Goal"]
    # Stanisic 17:35; Grimaldo 49:03 and Frimpong 94:38 come after 46:58 of first half:
    # 46:58 + 4:03 = 51:01 and 46:58 + 49:38 = 96:36 into the replay.
    assert goals == [17, 51, 96]


@pytest.mark.parametrize(
    "event",
    [
        None,
        {"speed": 10},
        {"matchId": "../etc", "speed": 10},
        {"matchId": MATCH_ID},
        {"matchId": MATCH_ID, "speed": 0},
        {"matchId": MATCH_ID, "speed": 61},
        {"matchId": MATCH_ID, "speed": True},
        {"matchId": MATCH_ID, "speed": 10, "minute": -1},
        {"matchId": MATCH_ID, "speed": 10, "minute": 1.5},
    ],
)
def test_bad_requests_are_rejected(event):
    with pytest.raises(ValueError):
        handler.parse_request(event)


# --- put_all retries ---


class FlakyKinesis:
    """Fails the given record positions on the first call, then accepts everything."""

    def __init__(self, fail_first: set[int], always_fail: bool = False):
        self.calls: list[list[bytes]] = []
        self.fail_first = fail_first
        self.always_fail = always_fail

    def put_records(self, StreamName, Records):  # noqa: N803 - boto3 argument names
        self.calls.append([r["Data"] for r in Records])
        failing = self.fail_first if len(self.calls) == 1 or self.always_fail else set()
        results = [
            {"ErrorCode": "ProvisionedThroughputExceededException"} if i in failing else {}
            for i in range(len(Records))
        ]
        return {"FailedRecordCount": len(failing), "Records": results}


def records(n: int) -> list[dict]:
    return [{"Data": f"r{i}".encode(), "PartitionKey": "m"} for i in range(n)]


def test_only_failed_records_are_retried():
    client = FlakyKinesis(fail_first={1, 3})
    retried = handler.put_all(client, STREAM, records(5), sleep=lambda _: None)
    assert retried == 2
    assert client.calls[1] == [b"r1", b"r3"]


def test_batches_of_500():
    client = FlakyKinesis(fail_first=set())
    handler.put_all(client, STREAM, records(1100), sleep=lambda _: None)
    assert [len(call) for call in client.calls] == [500, 500, 100]


def test_gives_up_after_max_attempts():
    client = FlakyKinesis(fail_first={0}, always_fail=True)
    with pytest.raises(handler.PublishError):
        handler.put_all(client, STREAM, records(2), sleep=lambda _: None)
    assert len(client.calls) == handler.MAX_ATTEMPTS


# --- handler against moto ---


def test_first_minute_lands_in_kinesis_with_match_id_key(aws):
    result = handler.lambda_handler({"matchId": MATCH_ID, "speed": 10}, FakeContext())

    assert result["minute"] == 1
    assert result["waitSeconds"] == 6
    assert result["totalMinutes"] == 98
    assert result["done"] is False
    assert result["published"] == result["publishedTotal"] == 4  # Starting XI and Half Start x2
    stored = read_stream(aws)
    assert len(stored) == 4
    assert {r["PartitionKey"] for r in stored} == {MATCH_ID}
    envelope = Envelope.from_json(stored[0]["Data"].decode())
    assert envelope.type == "Starting XI"
    assert envelope.emitted_at is not None


def test_loop_until_final_whistle_publishes_every_event_in_order(aws):
    state = {"matchId": MATCH_ID, "speed": 60}
    calls = 0
    while True:
        state = handler.lambda_handler(state, FakeContext())
        calls += 1
        if state["done"]:
            break

    expected = fixture_events()
    assert calls == 98
    assert state["publishedTotal"] == len(expected)
    seqs = [Envelope.from_json(r["Data"].decode()).seq for r in read_stream(aws)]
    assert seqs == [e.seq for e in expected]
    assert seqs == sorted(seqs)


def test_minute_after_final_whistle_is_an_error(aws):
    with pytest.raises(ValueError, match="final whistle"):
        handler.lambda_handler({"matchId": MATCH_ID, "speed": 10, "minute": 98}, FakeContext())


def test_unknown_match_fails(aws):
    with pytest.raises(ClientError, match="NoSuchKey"):
        handler.lambda_handler({"matchId": "404", "speed": 10}, FakeContext())
