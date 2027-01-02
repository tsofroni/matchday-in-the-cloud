"""Processor: the first consumer of the stream. One invocation handles one batch of records.

The event source mapping (MatchdayStack) delivers up to 100 records, or whatever arrived within
1 second, from the single shard in order. For each record:

1. Decode and validate the envelope. A record that is not an envelope raises, so it is reported
   in batchItemFailures (partial batch response) while the other records are still applied.
   Lambda then retries from that record, at most 3 times, splitting the batch in half each time,
   and finally sends a pointer to it (shard and sequence numbers) to the SQS on-failure
   destination. The stream keeps moving.
2. Enrich it (side, opponent, goal, on target, xG, lag) with the match header read from S3.
3. Key events (shots, goals, cards, ...) go to DynamoDB in one idempotent transaction, see
   state.py. A goal that was stored, or stored earlier but never announced, becomes a MatchGoal
   event on the default EventBridge bus.

Tracking frames (synthetic positional data, Phase 6 load test) are only counted and timed: no
match header, no enrichment, no DynamoDB, no live message. The Lambda consumer then measures pure
stream throughput (ADR 0007).

After the batch, once per match: the match clock moves to the highest seq seen, and one live
message (the new state plus the batch's key events) goes to the AppSync Events channel
/matches/{matchId} for the fan page, see live.py. A failed live message does not fail the batch:
DynamoDB holds the truth, and the page catches up from it (ADR 0006).
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.batch import (
    BatchProcessor,
    EventType,
    process_partial_response,
)
from aws_lambda_powertools.utilities.batch.exceptions import BatchProcessingError
from aws_lambda_powertools.utilities.data_classes.kinesis_stream_event import (
    KinesisStreamRecord,
)
from aws_lambda_powertools.utilities.typing import LambdaContext

from services.common.envelope import Envelope
from services.common.key_events import is_key_event
from services.common.live_event import channel_for, live_event, live_state
from services.common.tracking import is_tracking
from services.common.xg import XgModel, load_default_model
from services.processor.enrich import enrich, iso, lag_ms, utc_now
from services.processor.live import LivePublisher
from services.processor.state import MatchStateStore

logger = Logger()
tracer = Tracer()
metrics = Metrics()

GOAL_SOURCE = "matchday.processor"
GOAL_DETAIL_TYPE = "MatchGoal"


class GoalPublishError(RuntimeError):
    """EventBridge did not accept the MatchGoal event; the record is retried."""


@dataclass
class BatchStats:
    processed: int = 0
    duplicates: int = 0
    goals_published: int = 0
    max_lag_ms: float | None = None
    live_published: int = 0
    live_failed: int = 0
    max_publish_lag_ms: float | None = None
    tracking_frames: int = 0
    max_tracking_lag_ms: float | None = None
    # matchId -> (seq, matchClock, period) of the furthest event in this batch
    clocks: dict[str, tuple[int, str, int]] = field(default_factory=dict)
    # matchId -> key events of this batch (new or duplicate) and the earliest emittedAt
    key_events: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    first_emitted: dict[str, str] = field(default_factory=dict)


class Processor:
    def __init__(
        self,
        *,
        store: MatchStateStore,
        s3,
        events,
        bucket: str,
        now: Callable[[], datetime] = utc_now,
        xg_model: XgModel | None = None,
        live: LivePublisher | None = None,
    ):
        self.store = store
        self.s3 = s3
        self.events = events
        self.bucket = bucket
        self.now = now
        self.xg_model = xg_model or load_default_model()
        self.live = live or LivePublisher(None)
        self._headers: dict[str, dict[str, Any]] = {}
        self.stats = BatchStats()

    def header(self, match_id: str) -> dict[str, Any]:
        """Home and away team of a match, read once per warm container."""
        if match_id not in self._headers:
            body = self.s3.get_object(Bucket=self.bucket, Key=f"matches/{match_id}.json")["Body"]
            self._headers[match_id] = json.loads(body.read())["match"]
        return self._headers[match_id]

    def handle_envelope(self, envelope: Envelope) -> None:
        if is_tracking(envelope):
            self.handle_frame(envelope)
            return
        header = self.header(envelope.match_id)
        enriched = enrich(envelope, header, self.now(), self.xg_model)
        stats = self.stats
        stats.processed += 1
        if enriched["lagMs"] is not None:
            stats.max_lag_ms = max(stats.max_lag_ms or 0.0, enriched["lagMs"])
        current = stats.clocks.get(envelope.match_id)
        if current is None or envelope.seq > current[0]:
            stats.clocks[envelope.match_id] = (envelope.seq, envelope.match_clock, envelope.period)
        emitted = envelope.emitted_at
        first = stats.first_emitted.get(envelope.match_id)
        if emitted and (first is None or emitted < first):
            stats.first_emitted[envelope.match_id] = emitted

        if not is_key_event(envelope):
            return
        applied = self.store.apply_key_event(enriched, header)
        if not applied:
            stats.duplicates += 1
        # Duplicates go out again too: the page merges by eventId, so a retried batch is harmless.
        stats.key_events.setdefault(envelope.match_id, []).append(enriched)
        if enriched["isGoal"] and (
            applied
            or not self.store.goal_published(envelope.match_id, envelope.seq, envelope.event_id)
        ):
            self.publish_goal(enriched, header)

    def handle_frame(self, envelope: Envelope) -> None:
        """A tracking frame: count it and measure its lag, nothing else."""
        stats = self.stats
        stats.tracking_frames += 1
        lag = lag_ms(envelope.emitted_at, self.now())
        if lag is not None:
            stats.max_tracking_lag_ms = max(stats.max_tracking_lag_ms or 0.0, lag)

    def publish_goal(self, enriched: dict[str, Any], header: dict[str, Any]) -> None:
        match_id, seq = enriched["matchId"], enriched["seq"]
        score = self.store.score_after(match_id, seq)
        detail = {
            "matchId": match_id,
            "eventId": enriched["eventId"],
            "seq": seq,
            "matchClock": enriched["matchClock"],
            "team": enriched["team"],  # for "Own Goal For" this is already the credited team
            "side": enriched["scoringSide"],
            "player": enriched["player"],
            "ownGoal": enriched["type"] == "Own Goal For",
            "homeTeam": header["homeTeam"],
            "awayTeam": header["awayTeam"],
            "score": score,
            "xg": enriched.get("xg"),  # None for an own goal
            "xgText": "own goal" if enriched.get("xg") is None else f"xG {enriched['xg']:.2f}",
            "emittedAt": enriched["emittedAt"],
            "processedAt": enriched["processedAt"],
            "publishedAt": iso(self.now()),
        }
        response = self.events.put_events(
            Entries=[
                {
                    "Source": GOAL_SOURCE,
                    "DetailType": GOAL_DETAIL_TYPE,
                    "Detail": json.dumps(detail),
                    "EventBusName": "default",
                }
            ]
        )
        if response.get("FailedEntryCount"):
            raise GoalPublishError(f"MatchGoal not accepted: {response['Entries']}")
        self.store.mark_goal_published(match_id, seq, enriched["eventId"])
        self.stats.goals_published += 1
        logger.info("Goal published", extra={"goal": detail})

    def record_handler(self, record: KinesisStreamRecord) -> None:
        # Raises EnvelopeError or UnicodeDecodeError for a poisoned record.
        envelope = Envelope.from_json(record.kinesis.data_as_text())
        self.handle_envelope(envelope)

    def process(self, event: dict, context: LambdaContext | None) -> dict:
        self.stats = BatchStats()
        processor = BatchProcessor(event_type=EventType.KinesisDataStreams)
        response = process_partial_response(
            event=event, record_handler=self.record_handler, processor=processor, context=context
        )
        # The clock moves once per batch and match, never backwards, also for partial failures.
        for match_id, (seq, clock, period) in self.stats.clocks.items():
            self.store.advance_clock(match_id, seq, clock, period)
            self.publish_live(match_id)
        return response

    def publish_live(self, match_id: str) -> None:
        """One message per match and batch: the state after the batch plus its key events."""
        if not self.live.enabled:
            return
        stats = self.stats
        try:
            state = self.store.read_state(match_id)
            if state is None:  # no key event stored yet, e.g. a replay started mid-match
                return
            published = self.now()
            message = {
                "type": "update",
                "matchId": match_id,
                "state": live_state(state),
                "events": [live_event(e) for e in stats.key_events.get(match_id, [])],
                "publishedAt": iso(published),
            }
            self.live.publish(channel_for(match_id), message)
        except Exception:  # the stream must keep moving; the page heals from catch-up
            stats.live_failed += 1
            logger.exception("Live message not published", extra={"matchId": match_id})
            return
        stats.live_published += 1
        lag = lag_ms(stats.first_emitted.get(match_id), published)
        if lag is not None:
            stats.max_publish_lag_ms = max(stats.max_publish_lag_ms or 0.0, lag)


def build_processor() -> Processor:
    return Processor(
        store=MatchStateStore(boto3.client("dynamodb"), os.environ["TABLE_NAME"]),
        s3=boto3.client("s3"),
        events=boto3.client("events"),
        bucket=os.environ["MATCH_BUCKET"],
        live=LivePublisher(os.environ.get("EVENTS_HTTP_DOMAIN")),
    )


_processor: Processor | None = None


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics
def lambda_handler(event: dict, context: LambdaContext) -> dict:
    global _processor
    if _processor is None:
        _processor = build_processor()
    try:
        response = _processor.process(event, context)
    except BatchProcessingError:
        # Every record failed, so the invocation fails and Lambda retries the batch. This is the
        # normal path for a poisoned record once bisecting has isolated it, so count it here:
        # the metrics below are never reached, and log_metrics still flushes on the way out.
        failed = len(event.get("Records", []))
        metrics.add_metric(name="RecordsFailed", unit=MetricUnit.Count, value=failed)
        logger.warning("Every record in the batch failed", extra={"failed": failed})
        raise
    stats = _processor.stats
    failures = len(response.get("batchItemFailures", []))
    metrics.add_metric(name="EventsProcessed", unit=MetricUnit.Count, value=stats.processed)
    metrics.add_metric(name="DuplicatesSkipped", unit=MetricUnit.Count, value=stats.duplicates)
    metrics.add_metric(name="GoalsPublished", unit=MetricUnit.Count, value=stats.goals_published)
    metrics.add_metric(name="RecordsFailed", unit=MetricUnit.Count, value=failures)
    if stats.max_lag_ms is not None:
        metrics.add_metric(
            name="EmitToProcessMs", unit=MetricUnit.Milliseconds, value=stats.max_lag_ms
        )
    if stats.tracking_frames:
        metrics.add_metric(
            name="TrackingFrames", unit=MetricUnit.Count, value=stats.tracking_frames
        )
    if stats.max_tracking_lag_ms is not None:
        metrics.add_metric(
            name="TrackingLagMs", unit=MetricUnit.Milliseconds, value=stats.max_tracking_lag_ms
        )
    if _processor.live.enabled:
        metrics.add_metric(name="LivePublished", unit=MetricUnit.Count, value=stats.live_published)
        metrics.add_metric(name="PublishFailed", unit=MetricUnit.Count, value=stats.live_failed)
    if stats.max_publish_lag_ms is not None:
        metrics.add_metric(
            name="EmitToPublishMs", unit=MetricUnit.Milliseconds, value=stats.max_publish_lag_ms
        )
    logger.info(
        "Batch processed",
        extra={
            "records": len(event.get("Records", [])),
            "processed": stats.processed,
            "duplicates": stats.duplicates,
            "goals": stats.goals_published,
            "failed": failures,
            "maxLagMs": stats.max_lag_ms,
            "livePublished": stats.live_published,
            "liveFailed": stats.live_failed,
            "maxPublishLagMs": stats.max_publish_lag_ms,
            "trackingFrames": stats.tracking_frames,
            "maxTrackingLagMs": stats.max_tracking_lag_ms,
        },
    )
    return response
