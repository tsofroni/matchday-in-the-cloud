"""Catch-up: everything a fan page needs when it opens in the middle of a match.

GET /api/matches/{matchId} behind CloudFront (the function URL accepts only CloudFront's signed
requests, AuthType AWS_IAM with origin access control). Returns:
- state: score, xG, shots, clock and status (services.common.live_event.live_state),
- events: every key event so far in match order, the same shape as the live messages,
- realtime: where and how to subscribe for what comes next (AppSync Events host, channel and the
  public, subscribe-only API key).

The response may be cached for 2 seconds at the edge, so a crowd arriving at once costs a few
Lambda invocations, not one per viewer. The page subscribes first and fetches this second, then
merges by eventId and keeps the newest state by lastSeq, so nothing falls into the gap.
"""

from __future__ import annotations

import json
import os
import re
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from services.common.live_event import channel_for, live_event, live_state
from services.processor.state import MatchStateStore

logger = Logger()
tracer = Tracer()
metrics = Metrics()

PATH_PATTERN = re.compile(r"^/api/matches/(\d{1,12})/?$")
CACHE_SECONDS = 2

_store: MatchStateStore | None = None


def _response(status: int, body: dict[str, Any]) -> dict[str, Any]:
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json",
            "Cache-Control": f"public, max-age={CACHE_SECONDS}",
        },
        "body": json.dumps(body, separators=(",", ":")),
    }


def realtime_config(match_id: str) -> dict[str, str]:
    return {
        "httpHost": os.environ.get("EVENTS_HTTP_DOMAIN", ""),
        "realtimeHost": os.environ.get("EVENTS_REALTIME_DOMAIN", ""),
        "apiKey": os.environ.get("EVENTS_API_KEY", ""),
        "channel": channel_for(match_id),
    }


def catch_up(store: MatchStateStore, event: dict[str, Any]) -> dict[str, Any]:
    method = event.get("requestContext", {}).get("http", {}).get("method", "GET")
    if method not in ("GET", "HEAD"):
        return _response(405, {"error": "method not allowed"})
    match = PATH_PATTERN.match(event.get("rawPath", ""))
    if not match:
        return _response(400, {"error": "expected /api/matches/<numeric matchId>"})
    match_id = match.group(1)
    realtime = realtime_config(match_id)
    state = store.read_state(match_id)
    if state is None:
        # Not started (or reset): the page still subscribes and waits for the first message.
        return _response(404, {"error": "no state for this match yet", "realtime": realtime})
    events = sorted(store.all_events(match_id), key=lambda item: item["seq"])
    return _response(
        200,
        {
            "state": live_state(state),
            "events": [live_event(item) for item in events],
            "realtime": realtime,
        },
    )


@logger.inject_lambda_context
@tracer.capture_lambda_handler
@metrics.log_metrics
def lambda_handler(event: dict, context: LambdaContext) -> dict:
    global _store
    if _store is None:
        _store = MatchStateStore(boto3.client("dynamodb"), os.environ["TABLE_NAME"])
    response = catch_up(_store, event)
    metrics.add_metric(name="CatchUpRequests", unit=MetricUnit.Count, value=1)
    logger.info("Catch-up", extra={"path": event.get("rawPath"), "status": response["statusCode"]})
    return response
