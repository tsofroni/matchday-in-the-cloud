"""Fargate consumer: the stateful comparison for the Phase 6 load test (ADR 0007).

A long-running process on one small Fargate task reads the single shard with GetRecords, the
way a container consumer would, and does what a Lambda invocation cannot do on its own: it keeps
state in memory across every record. Here that state is the distance each player has covered,
per match, from one tracking frame to the next.

Every 10 seconds it sends its numbers to CloudWatch (namespace Matchday,
service=fargate-consumer): frames consumed, the largest emit-to-consume lag, the largest
MillisBehindLatest reported by Kinesis, and read throttles. `make load-report` reads them next
to the Lambda consumer's.

This file runs as `python3 -c "<this file>"` in the public AWS Lambda Python base image, which
already contains boto3. So it imports nothing from this repository, and no container image is
built (the project has no Docker; see ADR 0007).
"""

from __future__ import annotations

import json
import math
import os
import time
from datetime import UTC, datetime

NAMESPACE = "Matchday"
SERVICE = "fargate-consumer"
FLUSH_SECONDS = 10
POLL_SECONDS = 0.25  # at most 4 GetRecords calls a second; the shard allows 5 for all readers
GET_LIMIT = 10_000


def parse_frame(data: bytes) -> dict | None:
    """The envelope of a tracking frame, or None for anything else (key events, bad data)."""
    try:
        envelope = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(envelope, dict) or envelope.get("type") != "Tracking":
        return None
    return envelope


def lag_ms(emitted_at: str | None, now: datetime) -> float | None:
    if not isinstance(emitted_at, str):
        return None
    try:
        emitted = datetime.fromisoformat(emitted_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (now - emitted).total_seconds() * 1000


def player_positions(details: object) -> dict[str, tuple[float, float]]:
    """{"home-7": (x, y), ...} from a frame's details; anything malformed is skipped."""
    positions: dict[str, tuple[float, float]] = {}
    if not isinstance(details, dict):
        return positions
    for side in ("home", "away"):
        for entry in details.get(side) or []:
            if (
                isinstance(entry, list)
                and len(entry) == 3
                and all(isinstance(v, int | float) and not isinstance(v, bool) for v in entry)
            ):
                positions[f"{side}-{int(entry[0])}"] = (float(entry[1]), float(entry[2]))
    return positions


class Distances:
    """Distance covered per player and match, from consecutive frames. The stateful part."""

    # A jump longer than this between two frames is a new replay or a gap, not running.
    MAX_STEP = 5.0

    def __init__(self) -> None:
        self.last: dict[tuple[str, str], tuple[float, float]] = {}
        self.total: dict[tuple[str, str], float] = {}

    def add(self, match_id: str, positions: dict[str, tuple[float, float]]) -> None:
        for player, position in positions.items():
            key = (match_id, player)
            previous = self.last.get(key)
            if previous is not None:
                step = math.dist(previous, position)
                if step <= self.MAX_STEP:
                    self.total[key] = self.total.get(key, 0.0) + step
            self.last[key] = position

    def leaders(self, match_id: str, count: int = 3) -> list[tuple[str, float]]:
        rows = [(player, km) for (match, player), km in self.total.items() if match == match_id]
        return sorted(rows, key=lambda row: row[1], reverse=True)[:count]


class Window:
    """What happened since the last flush."""

    def __init__(self) -> None:
        self.frames = 0
        self.max_lag_ms: float | None = None
        self.max_behind_ms: float | None = None
        self.read_throttles = 0

    def add_lag(self, value: float | None) -> None:
        if value is not None:
            self.max_lag_ms = value if self.max_lag_ms is None else max(self.max_lag_ms, value)

    def add_behind(self, value: float | None) -> None:
        if value is not None:
            self.max_behind_ms = (
                value if self.max_behind_ms is None else max(self.max_behind_ms, value)
            )

    def metric_data(self, timestamp: datetime) -> list[dict]:
        dims = [{"Name": "service", "Value": SERVICE}]
        data = [
            {
                "MetricName": "FramesConsumed",
                "Dimensions": dims,
                "Timestamp": timestamp,
                "Value": self.frames,
                "Unit": "Count",
            },
            {
                "MetricName": "ReadThrottled",
                "Dimensions": dims,
                "Timestamp": timestamp,
                "Value": self.read_throttles,
                "Unit": "Count",
            },
        ]
        for name, value in (
            ("ConsumeLagMs", self.max_lag_ms),
            ("MillisBehindLatest", self.max_behind_ms),
        ):
            if value is not None:
                data.append(
                    {
                        "MetricName": name,
                        "Dimensions": dims,
                        "Timestamp": timestamp,
                        "Value": round(value, 1),
                        "Unit": "Milliseconds",
                    }
                )
        return data


def handle_records(records: list[dict], window: Window, distances: Distances, now: datetime):
    for record in records:
        frame = parse_frame(record["Data"])
        if frame is None:
            continue
        window.frames += 1
        window.add_lag(lag_ms(frame.get("emittedAt"), now))
        distances.add(str(frame.get("matchId")), player_positions(frame.get("details")))


def first_shard_iterator(kinesis, stream_name: str) -> str:
    shard_id = kinesis.list_shards(StreamName=stream_name)["Shards"][0]["ShardId"]
    return kinesis.get_shard_iterator(
        StreamName=stream_name, ShardId=shard_id, ShardIteratorType="LATEST"
    )["ShardIterator"]


def consume(
    kinesis,
    cloudwatch,
    stream_name: str,
    *,
    clock=time.monotonic,
    sleep=time.sleep,
    utcnow=lambda: datetime.now(UTC),
    max_polls: int | None = None,
) -> Distances:
    """Poll the shard forever (or max_polls times, for tests) and flush metrics every 10 s."""
    distances = Distances()
    window = Window()
    iterator = first_shard_iterator(kinesis, stream_name)
    last_flush = clock()
    polls = 0
    while max_polls is None or polls < max_polls:
        polls += 1
        began = clock()
        try:
            response = kinesis.get_records(ShardIterator=iterator, Limit=GET_LIMIT)
        except kinesis.exceptions.ProvisionedThroughputExceededException:
            window.read_throttles += 1
            sleep(1.0)
            continue
        except kinesis.exceptions.ExpiredIteratorException:
            iterator = first_shard_iterator(kinesis, stream_name)
            continue
        iterator = response["NextShardIterator"]
        handle_records(response["Records"], window, distances, utcnow())
        window.add_behind(response.get("MillisBehindLatest"))
        if clock() - last_flush >= FLUSH_SECONDS:
            flush(cloudwatch, window, distances, utcnow())
            window = Window()
            last_flush = clock()
        # Catching up: poll again at once, but never more than 4 times a second.
        rest = POLL_SECONDS - (clock() - began)
        if rest > 0:
            sleep(rest)
    return distances


def flush(cloudwatch, window: Window, distances: Distances, now: datetime) -> None:
    cloudwatch.put_metric_data(Namespace=NAMESPACE, MetricData=window.metric_data(now))
    leaders = [(player, round(value)) for player, value in distances.leaders("load-01")]
    print(
        json.dumps(
            {
                "message": "Window flushed",
                "frames": window.frames,
                "maxLagMs": window.max_lag_ms,
                "maxBehindMs": window.max_behind_ms,
                "readThrottles": window.read_throttles,
                "matchesTracked": len({match for match, _ in distances.total}),
                "load01Leaders": leaders,  # distance in pitch units: the state survives
            }
        ),
        flush=True,
    )


def main() -> None:
    import boto3  # in the container image; imported here so tests need no AWS client

    region = os.environ.get("AWS_REGION", "eu-central-1")
    consume(
        boto3.client("kinesis", region_name=region),
        boto3.client("cloudwatch", region_name=region),
        os.environ["STREAM_NAME"],
    )


if __name__ == "__main__":
    main()
