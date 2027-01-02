"""Fargate consumer: stateful distances across frames, lag and MillisBehindLatest per window."""

import json
from datetime import UTC, datetime
from pathlib import Path

from services.common.tracking import TrackingMatch
from services.fargate_consumer import consumer

NOW = datetime(2027, 1, 2, 12, 0, 1, tzinfo=UTC)


def frame_bytes(frame, emitted="2027-01-02T12:00:00.000Z") -> bytes:
    return (frame.with_emitted_at(emitted).to_json() + "\n").encode()


def test_only_tracking_frames_are_parsed():
    frame = next(TrackingMatch("load-01").frames(1))
    assert consumer.parse_frame(frame_bytes(frame))["type"] == "Tracking"
    assert consumer.parse_frame(b'{"type": "Shot"}') is None
    assert consumer.parse_frame(b"not json") is None
    assert consumer.parse_frame(b"\xff\xfe") is None


def test_distance_accumulates_across_frames_per_match_and_player():
    distances = consumer.Distances()
    distances.add("m1", {"home-7": (10.0, 10.0)})
    distances.add("m1", {"home-7": (13.0, 14.0)})  # 5 units
    distances.add("m1", {"home-7": (13.0, 15.0)})  # 1 unit
    distances.add("m2", {"home-7": (50.0, 50.0)})
    assert distances.total[("m1", "home-7")] == 6.0
    assert ("m2", "home-7") not in distances.total  # a first position covers no distance
    assert distances.leaders("m1") == [("home-7", 6.0)]


def test_a_jump_is_not_counted_as_running():
    distances = consumer.Distances()
    distances.add("m", {"away-9": (0.0, 0.0)})
    distances.add("m", {"away-9": (60.0, 40.0)})
    assert distances.total.get(("m", "away-9"), 0.0) == 0.0


def test_malformed_positions_are_skipped():
    details = {"home": [[7, 1.0, 2.0], [8, "x", 2.0], [True, 1.0, 1.0], "bad"], "away": None}
    assert consumer.player_positions(details) == {"home-7": (1.0, 2.0)}
    assert consumer.player_positions("nope") == {}


class FakeKinesis:
    class exceptions:  # noqa: N801 (mirrors boto3's client.exceptions)
        class ProvisionedThroughputExceededException(Exception):
            pass

        class ExpiredIteratorException(Exception):
            pass

    def __init__(self, responses):
        self.responses = list(responses)

    def list_shards(self, StreamName):
        return {"Shards": [{"ShardId": "shardId-000000000000"}]}

    def get_shard_iterator(self, **kwargs):
        assert kwargs["ShardIteratorType"] == "LATEST"
        return {"ShardIterator": "it-0"}

    def get_records(self, ShardIterator, Limit):
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeCloudWatch:
    def __init__(self):
        self.calls = []

    def put_metric_data(self, Namespace, MetricData):
        self.calls.append((Namespace, MetricData))


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += max(seconds, 0)


def test_consume_counts_frames_tracks_lag_and_flushes(capsys):
    frames = list(TrackingMatch("load-01", seed=1).frames(0.2))  # 5 frames
    records = [{"Data": frame_bytes(f)} for f in frames]
    throttle = FakeKinesis.exceptions.ProvisionedThroughputExceededException()
    kinesis = FakeKinesis(
        [
            {"Records": records[:3], "NextShardIterator": "it-1", "MillisBehindLatest": 4000},
            throttle,
            {"Records": records[3:], "NextShardIterator": "it-2", "MillisBehindLatest": 0},
        ]
        + [{"Records": [], "NextShardIterator": "it-3", "MillisBehindLatest": 0}] * 40
    )
    cloudwatch = FakeCloudWatch()
    clock = Clock()
    distances = consumer.consume(
        kinesis,
        cloudwatch,
        "matchday-events",
        clock=clock,
        sleep=clock.sleep,
        utcnow=lambda: NOW,
        max_polls=43,
    )
    namespace, data = cloudwatch.calls[0]
    assert namespace == "Matchday"
    values = {d["MetricName"]: d["Value"] for d in data}
    assert values["FramesConsumed"] == 5
    assert values["ReadThrottled"] == 1
    assert values["MillisBehindLatest"] == 4000
    assert values["ConsumeLagMs"] == 1000.0
    assert all(d["Dimensions"] == [{"Name": "service", "Value": "fargate-consumer"}] for d in data)
    assert distances.leaders("load-01")  # the state survived across the polls
    log = json.loads(capsys.readouterr().out.splitlines()[0])
    assert log["frames"] == 5 and log["matchesTracked"] == 1


def test_the_source_runs_as_a_standalone_script():
    # The task runs `python3 -c <file>`: it must not import anything from this repository.
    text = Path(consumer.__file__).read_text(encoding="utf-8")
    assert "from services" not in text and "import services" not in text
    compile(text, "consumer.py", "exec")
