"""Publisher: put every event of one match minute into Kinesis.

The Step Functions match clock calls this function once per replay minute and waits 60 / speed
seconds between calls. Input: {"matchId", "speed", "minute"?, "publishedTotal"?}. The output is
the input of the next loop: the next minute, a running total and a "done" flag for the final
whistle. Minutes count playing time from kick-off (half-time skipped, stoppage time kept), the
same timeline as the local replay in generator/replay.py.

The converted match is read from S3 (matches/<matchId>.json) once per warm container.
Events go out with put_records and matchId as partition key, so a match lands on one shard in
order. Records that fail inside a batch (throttling) are retried on their own; that can reorder
them, which is why every envelope carries seq and consumers sort or check by it.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from services.common.envelope import Envelope
from services.common.timeline import replay_offsets

logger = Logger()
tracer = Tracer()
metrics = Metrics()

MATCH_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MIN_SPEED, MAX_SPEED = 1, 60
MAX_BATCH = 500  # put_records limit per call
MAX_ATTEMPTS = 5


class PublishError(RuntimeError):
    """Some records could not be written even after retries."""


@dataclass(frozen=True)
class Request:
    match_id: str
    speed: float
    minute: int
    published_total: int


def parse_request(event: Any) -> Request:
    if not isinstance(event, dict):
        raise ValueError("event must be an object with matchId and speed")
    match_id = event.get("matchId")
    if not isinstance(match_id, str) or not MATCH_ID_PATTERN.match(match_id):
        raise ValueError("matchId must be 1-64 letters, digits, '-' or '_'")
    speed = event.get("speed")
    if isinstance(speed, bool) or not isinstance(speed, int | float):
        raise ValueError("speed must be a number")
    if not MIN_SPEED <= speed <= MAX_SPEED:
        raise ValueError(f"speed must be between {MIN_SPEED} and {MAX_SPEED}")
    minute = event.get("minute", 0)
    total = event.get("publishedTotal", 0)
    for name, value in (("minute", minute), ("publishedTotal", total)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    return Request(match_id, float(speed), minute, total)


def wait_seconds(speed: float) -> int:
    """Seconds the match clock waits between two minutes. Step Functions needs whole seconds."""
    return max(1, round(60 / speed))


def group_by_minute(envelopes: Sequence[Envelope]) -> list[list[Envelope]]:
    """Events per replay minute: index 0 holds the first 60 seconds of play, and so on."""
    offsets = replay_offsets(envelopes)
    minutes: list[list[Envelope]] = [[] for _ in range(int(max(offsets, default=0) // 60) + 1)]
    for envelope, offset in zip(envelopes, offsets, strict=True):
        minutes[int(offset // 60)].append(envelope)
    return minutes


def put_all(
    client,
    stream_name: str,
    records: list[dict[str, Any]],
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Write records in batches of 500, retrying only the failed ones. Returns the retry count."""
    retried = 0
    for start in range(0, len(records), MAX_BATCH):
        pending = records[start : start + MAX_BATCH]
        for attempt in range(MAX_ATTEMPTS):
            response = client.put_records(StreamName=stream_name, Records=pending)
            if not response.get("FailedRecordCount"):
                break
            pending = [
                record
                for record, result in zip(pending, response["Records"], strict=True)
                if result.get("ErrorCode")
            ]
            retried += len(pending)
            logger.warning(
                "Retrying failed records", extra={"failed": len(pending), "attempt": attempt + 1}
            )
            sleep(min(0.1 * 2**attempt, 2.0))
        else:
            raise PublishError(f"{len(pending)} records failed after {MAX_ATTEMPTS} attempts")
    return retried


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


# Warm containers keep the parsed match: one S3 read per container, not one per minute.
_minutes_cache: dict[str, list[list[Envelope]]] = {}


@tracer.capture_method
def load_minutes(s3, bucket: str, match_id: str) -> list[list[Envelope]]:
    if match_id not in _minutes_cache:
        body = s3.get_object(Bucket=bucket, Key=f"matches/{match_id}.json")["Body"].read()
        data = json.loads(body)
        envelopes = [Envelope.from_dict(item) for item in data["events"]]
        envelopes.sort(key=lambda envelope: envelope.seq)
        _minutes_cache[match_id] = group_by_minute(envelopes)
    return _minutes_cache[match_id]


def publish_minute(
    request: Request,
    *,
    s3,
    kinesis,
    bucket: str,
    stream_name: str,
    now: Callable[[], str] = utc_now_iso,
    sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    minutes = load_minutes(s3, bucket, request.match_id)
    if request.minute >= len(minutes):
        raise ValueError(f"minute {request.minute} is after the final whistle ({len(minutes)})")
    envelopes = minutes[request.minute]
    records = [
        {
            # One JSON object per line: Firehose concatenates records as they are, and Athena
            # reads the archive line by line. json.loads ignores the trailing newline.
            "Data": (envelope.with_emitted_at(now()).to_json() + "\n").encode("utf-8"),
            "PartitionKey": envelope.match_id,
        }
        for envelope in envelopes
    ]
    retried = put_all(kinesis, stream_name, records, sleep=sleep) if records else 0

    next_minute = request.minute + 1
    metrics.add_metric(name="EventsPublished", unit=MetricUnit.Count, value=len(records))
    if retried:
        metrics.add_metric(name="RecordsRetried", unit=MetricUnit.Count, value=retried)
    return {
        "matchId": request.match_id,
        "speed": request.speed,
        "minute": next_minute,
        "matchClock": envelopes[-1].match_clock if envelopes else None,
        "published": len(records),
        "publishedTotal": request.published_total + len(records),
        "totalMinutes": len(minutes),
        "waitSeconds": wait_seconds(request.speed),
        "done": next_minute >= len(minutes),
    }


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics
def lambda_handler(event: dict, context: LambdaContext) -> dict:
    request = parse_request(event)
    result = publish_minute(
        request,
        s3=boto3.client("s3"),
        kinesis=boto3.client("kinesis"),
        bucket=os.environ["MATCH_BUCKET"],
        stream_name=os.environ["STREAM_NAME"],
    )
    logger.info("Minute published", extra=result)
    return result
