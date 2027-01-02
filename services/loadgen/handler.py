"""Load generator: N matches of synthetic tracking data, in real time, into the 1-shard stream.

One invocation is one step of the load test (Phase 6, ADR 0007). Input:
{"matches": N, "seconds": S}. It writes N x 25 records per second for S seconds, with partition
keys load-01 ... load-NN (all on the single shard), and returns what was offered and what the
shard accepted.

Throttled records are counted, never retried: the point is to see the gap between offered and
accepted load. The Kinesis client itself does not retry either, so put latencies are honest.

Frames come from services/common/tracking.py. One minute of frames is built once per container
and used as templates: every match replays the same movement with its own matchId, eventIds
and emittedAt. For the stream, only the record count and size matter, and building fresh
movement for 50 matches would cost more CPU than the put calls themselves.
"""

from __future__ import annotations

import json
import math
import os
import threading
import time
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.config import Config

from services.common.tracking import FPS, TrackingMatch

logger = Logger()
metrics = Metrics()

MAX_MATCHES = 80
MAX_SECONDS = 90
TICKS_PER_SECOND = 5  # records go out in 5 bursts a second
MAX_RECORDS_PER_CALL = 500
MAX_BYTES_PER_CALL = 4_500_000  # the limit is 5 MB including partition keys; stay below
TEMPLATE_SECONDS = 60
SENDER_THREADS = 4
THROTTLED = "ProvisionedThroughputExceededException"

_MATCH, _EVENT, _EMITTED = "__MATCH__", "__EVENT__", "__EMITTED__"


class LoadRequestError(ValueError):
    """The step input is not {"matches": 1-80, "seconds": 1-90}."""


@dataclass(frozen=True)
class Step:
    matches: int
    seconds: int


def parse_step(event: Any) -> Step:
    if not isinstance(event, dict):
        raise LoadRequestError("event must be an object with matches and seconds")
    values = []
    for name, high in (("matches", MAX_MATCHES), ("seconds", MAX_SECONDS)):
        value = event.get(name)
        if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= high:
            raise LoadRequestError(f"{name} must be a whole number from 1 to {high}")
        values.append(value)
    return Step(*values)


def build_templates(seconds: int = TEMPLATE_SECONDS, seed: int = 7) -> list[str]:
    """One JSON line per frame with placeholders for matchId, eventId and emittedAt."""
    match = TrackingMatch(_MATCH, home="Load Home", away="Load Away", seed=seed)
    templates = []
    for frame in match.frames(seconds):
        data = frame.to_dict()
        data["eventId"] = _EVENT
        data["emittedAt"] = _EMITTED
        templates.append(json.dumps(data, separators=(",", ":")) + "\n")
    return templates


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def match_key(index: int) -> str:
    return f"load-{index + 1:02d}"


@dataclass
class StepResult:
    offered_records: int = 0
    accepted_records: int = 0
    throttled_records: int = 0
    failed_records: int = 0
    offered_bytes: int = 0
    accepted_bytes: int = 0
    put_calls: int = 0
    late_ticks: int = 0
    latencies_ms: list[float] = field(default_factory=list)
    errors: dict[str, int] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def add_call(self, sizes: list[int], response: dict | None, error: str | None, ms: float):
        with self.lock:  # sender threads report here
            self._add_call(sizes, response, error, ms)

    def _add_call(self, sizes: list[int], response: dict | None, error: str | None, ms: float):
        self.put_calls += 1
        self.latencies_ms.append(ms)
        if response is None:  # the whole call failed
            self.failed_records += len(sizes)
            self.errors[error or "Unknown"] = self.errors.get(error or "Unknown", 0) + 1
            return
        for size, result in zip(sizes, response["Records"], strict=True):
            code = result.get("ErrorCode")
            if not code:
                self.accepted_records += 1
                self.accepted_bytes += size
            elif code == THROTTLED:
                self.throttled_records += 1
            else:
                self.failed_records += 1
                self.errors[code] = self.errors.get(code, 0) + 1


def percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return round(ordered[min(len(ordered) - 1, math.ceil(share * len(ordered)) - 1)], 1)


def _chunks(records: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    chunks, current, size = [], [], 0
    for record in records:
        record_size = len(record["Data"]) + len(record["PartitionKey"])
        if current and (
            len(current) == MAX_RECORDS_PER_CALL or size + record_size > MAX_BYTES_PER_CALL
        ):
            chunks.append(current)
            current, size = [], 0
        current.append(record)
        size += record_size
    if current:
        chunks.append(current)
    return chunks


def run_step(
    step: Step,
    *,
    kinesis,
    stream_name: str,
    templates: list[str],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    now: Callable[[], str] = utc_now_iso,
    executor: ThreadPoolExecutor | None = None,
) -> dict[str, Any]:
    """Send step.matches x 25 records a second for step.seconds seconds."""
    result = StepResult()
    frames_per_tick = FPS // TICKS_PER_SECOND
    ticks = step.seconds * TICKS_PER_SECOND
    tick_length = 1 / TICKS_PER_SECOND
    pending: list[Future] = []
    started_at = now()
    start = clock()

    def send(chunk: list[dict[str, Any]]) -> None:
        sizes = [len(r["Data"]) + len(r["PartitionKey"]) for r in chunk]
        began = clock()
        try:
            response = kinesis.put_records(StreamName=stream_name, Records=chunk)
            error = None
        except Exception as exc:  # throttled or broken call: count it, keep the pace
            response, error = None, type(exc).__name__
        result.add_call(sizes, response, error, (clock() - began) * 1000)

    for tick in range(ticks):
        due = start + tick * tick_length
        wait = due - clock()
        if wait > 0:
            sleep(wait)
        elif wait < -tick_length:
            result.late_ticks += 1  # the sender is behind: the offered rate is lower
        emitted = now()
        records = []
        first = tick * frames_per_tick
        for frame in range(first, first + frames_per_tick):
            template = templates[frame % len(templates)]
            for index in range(step.matches):
                key = match_key(index)
                data = (
                    template.replace(_MATCH, key, 1)
                    .replace(_EVENT, f"{key}/{frame}", 1)
                    .replace(_EMITTED, emitted, 1)
                ).encode("utf-8")
                records.append({"Data": data, "PartitionKey": key})
        result.offered_records += len(records)
        result.offered_bytes += sum(len(r["Data"]) + len(r["PartitionKey"]) for r in records)
        for chunk in _chunks(records):
            if executor is None:
                send(chunk)
            else:
                pending.append(executor.submit(send, chunk))
    for future in pending:
        future.result()
    # Rates over the nominal window: the last burst goes out at S - 0.2 s.
    elapsed = max(clock() - start, float(step.seconds))

    return {
        "matches": step.matches,
        "seconds": step.seconds,
        "startedAt": started_at,
        "endedAt": now(),
        "targetRecordsPerSecond": step.matches * FPS,
        "offeredRecords": result.offered_records,
        "acceptedRecords": result.accepted_records,
        "throttledRecords": result.throttled_records,
        "failedRecords": result.failed_records,
        "offeredBytes": result.offered_bytes,
        "acceptedBytes": result.accepted_bytes,
        "offeredRecordsPerSecond": round(result.offered_records / elapsed, 1),
        "acceptedRecordsPerSecond": round(result.accepted_records / elapsed, 1),
        "acceptedKBPerSecond": round(result.accepted_bytes / elapsed / 1000, 1),
        "avgRecordBytes": round(result.offered_bytes / max(result.offered_records, 1)),
        "putCalls": result.put_calls,
        "putLatencyMsP50": percentile(result.latencies_ms, 0.50),
        "putLatencyMsP95": percentile(result.latencies_ms, 0.95),
        "lateTicks": result.late_ticks,
        "errors": result.errors,
    }


_templates: list[str] | None = None


@logger.inject_lambda_context
@metrics.log_metrics
def lambda_handler(event: dict, context: LambdaContext) -> dict:
    global _templates
    step = parse_step(event)
    if _templates is None:
        _templates = build_templates()
    kinesis = boto3.client(
        "kinesis",
        config=Config(
            retries={"max_attempts": 1, "mode": "standard"},
            max_pool_connections=SENDER_THREADS * 2,
        ),
    )
    with ThreadPoolExecutor(max_workers=SENDER_THREADS) as executor:
        summary = run_step(
            step,
            kinesis=kinesis,
            stream_name=os.environ["STREAM_NAME"],
            templates=_templates,
            executor=executor,
        )
    # No per-step dimension: every extra dimension value would be one more custom metric.
    metrics.add_metric(name="LoadOffered", unit=MetricUnit.Count, value=summary["offeredRecords"])
    metrics.add_metric(name="LoadAccepted", unit=MetricUnit.Count, value=summary["acceptedRecords"])
    metrics.add_metric(
        name="LoadThrottled", unit=MetricUnit.Count, value=summary["throttledRecords"]
    )
    logger.info("Load step done", extra=summary)
    return summary
