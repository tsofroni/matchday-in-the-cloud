"""Catch-up Lambda: state plus every key event for a late joiner (moto DynamoDB)."""

import json

import pytest

from services.catchup import handler
from services.processor.state import MatchStateStore
from tests.services.test_processor import (
    MATCH_ID,
    TABLE,
    FakeContext,
    fixture_envelopes,
    run_match,
)


def url_event(path: str, method: str = "GET") -> dict:
    return {"rawPath": path, "requestContext": {"http": {"method": method}}}


@pytest.fixture
def realtime_env(monkeypatch):
    monkeypatch.setenv("EVENTS_HTTP_DOMAIN", "h.appsync-api.eu-central-1.amazonaws.com")
    monkeypatch.setenv(
        "EVENTS_REALTIME_DOMAIN", "h.appsync-realtime-api.eu-central-1.amazonaws.com"
    )
    monkeypatch.setenv("EVENTS_API_KEY", "da2-public")


def test_late_joiner_gets_the_state_and_every_event_in_order(processor, realtime_env):
    envelopes = fixture_envelopes()
    run_match(processor, envelopes)
    response = handler.catch_up(processor.store, url_event(f"/api/matches/{MATCH_ID}"))
    assert response["statusCode"] == 200
    assert response["headers"]["Cache-Control"] == "public, max-age=2"
    body = json.loads(response["body"])
    assert body["state"]["home"]["goals"] == 3
    assert body["state"]["status"] == "Full time"
    seqs = [event["seq"] for event in body["events"]]
    assert seqs == sorted(seqs) and len(seqs) == len(envelopes)
    assert body["realtime"] == {
        "httpHost": "h.appsync-api.eu-central-1.amazonaws.com",
        "realtimeHost": "h.appsync-realtime-api.eu-central-1.amazonaws.com",
        "apiKey": "da2-public",
        "channel": f"/matches/{MATCH_ID}",
    }


def test_join_at_minute_60_shows_the_score_at_minute_60(processor):
    envelopes = [e for e in fixture_envelopes() if e.clock_seconds < 60 * 60 and e.period <= 2]
    run_match(processor, envelopes)
    body = json.loads(
        handler.catch_up(processor.store, url_event(f"/api/matches/{MATCH_ID}"))["body"]
    )
    goals_by_60 = sum(1 for e in envelopes if e.details.get("outcome") == "Goal")
    assert body["state"]["home"]["goals"] == goals_by_60
    assert body["state"]["matchClock"] < "60:00"


def test_unknown_match_is_404_but_still_says_where_to_subscribe(aws, realtime_env):
    _, dynamodb = aws
    response = handler.catch_up(MatchStateStore(dynamodb, TABLE), url_event("/api/matches/42"))
    assert response["statusCode"] == 404
    assert json.loads(response["body"])["realtime"]["channel"] == "/matches/42"


@pytest.mark.parametrize(
    "path", ["/api/matches/abc", "/api/matches/", "/index.html", "/api/matches/1;drop"]
)
def test_bad_paths_are_400(aws, path):
    _, dynamodb = aws
    assert handler.catch_up(MatchStateStore(dynamodb, TABLE), url_event(path))["statusCode"] == 400


def test_only_reads_are_allowed(aws):
    _, dynamodb = aws
    event = url_event("/api/matches/1", method="POST")
    assert handler.catch_up(MatchStateStore(dynamodb, TABLE), event)["statusCode"] == 405


def test_lambda_handler_reads_the_table_from_the_environment(processor, monkeypatch):
    run_match(processor, fixture_envelopes()[:5])
    monkeypatch.setenv("TABLE_NAME", TABLE)
    monkeypatch.setattr(handler, "_store", None)
    response = handler.lambda_handler(url_event(f"/api/matches/{MATCH_ID}"), FakeContext())
    assert response["statusCode"] == 200
