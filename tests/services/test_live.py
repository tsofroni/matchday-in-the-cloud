"""Publishing to AppSync Events: a SigV4-signed POST, no real network."""

import json

import pytest
from botocore.credentials import Credentials

from services.common.live_event import channel_for, live_event, live_state
from services.processor.live import LivePublisher, LivePublishError

DOMAIN = "abc123.appsync-api.eu-central-1.amazonaws.com"


class FakeOpener:
    def __init__(self, response: dict | None = None):
        self.requests = []
        self.response = response if response is not None else {"successful": [{}], "failed": []}

    def __call__(self, request, timeout):
        self.requests.append((request, timeout))
        return json.dumps(self.response).encode()


def publisher(opener: FakeOpener) -> LivePublisher:
    return LivePublisher(
        DOMAIN,
        region="eu-central-1",
        credentials=Credentials("AKIDEXAMPLE", "secret", "token"),
        opener=opener,
    )


def test_message_is_posted_signed_to_the_event_endpoint():
    opener = FakeOpener()
    assert publisher(opener).publish("/matches/1", {"type": "update", "n": 1}) is True
    request, timeout = opener.requests[0]
    assert request.full_url == f"https://{DOMAIN}/event"
    assert request.get_method() == "POST"
    assert timeout == 2
    headers = {key.lower(): value for key, value in request.header_items()}
    assert headers["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/eu-central-1/appsync/aws4_request" in headers["authorization"]
    assert headers["x-amz-security-token"] == "token"
    body = json.loads(request.data)
    assert body["channel"] == "/matches/1"
    # AppSync Events takes each event as a JSON string.
    assert [json.loads(e) for e in body["events"]] == [{"type": "update", "n": 1}]


def test_rejected_message_raises():
    opener = FakeOpener({"successful": [], "failed": [{"code": 401, "message": "denied"}]})
    with pytest.raises(LivePublishError):
        publisher(opener).publish("/matches/1", {})


def test_without_a_domain_publishing_is_switched_off():
    opener = FakeOpener()
    live = LivePublisher(None, opener=opener)
    assert live.enabled is False
    assert live.publish("/matches/1", {}) is False
    assert opener.requests == []


def test_channel_and_live_shapes():
    assert channel_for("3895232") == "/matches/3895232"
    item = {
        "pk": "MATCH#1",
        "sk": "EVENT#000010#e1",
        "eventId": "e1",
        "seq": 10,
        "matchClock": "17:35",
        "period": 1,
        "type": "Shot",
        "team": "Bayer Leverkusen",
        "side": "home",
        "player": "Josip Stanišić",
        "isGoal": True,
        "scoringSide": "home",
        "onTarget": True,
        "xg": 0.1591,
        "location": [110.0, 30.0],
        "details": {"outcome": "Goal", "statsbombXg": 0.2, "bodyPart": "Right Foot"},
        "emittedAt": "2027-01-01T10:00:00.000Z",
        "lagMs": 900.0,
    }
    event = live_event(item)
    assert event["outcome"] == "Goal" and event["xg"] == 0.1591
    assert not {"pk", "sk", "location", "details", "lagMs", "statsbombXg"} & set(event)
    assert "commentary" not in event  # only once the commentary Lambda wrote one
    assert live_event({**item, "commentary": "A goal."})["commentary"] == "A goal."

    state = live_state(
        {
            "matchId": "1",
            "homeTeam": "A",
            "awayTeam": "B",
            "homeGoals": 2,
            "awayXg": 0.87474,
            "lastSeq": 99,
            "keyEvents": 12,
            "status": "Live",
            "matchClock": "45:00",
            "period": 1,
        }
    )
    assert state["home"]["goals"] == 2 and state["away"]["goals"] == 0
    assert state["away"]["xg"] == 0.8747 and state["home"]["shotsOnTarget"] == 0
    assert (state["lastSeq"], state["keyEvents"]) == (99, 12)
