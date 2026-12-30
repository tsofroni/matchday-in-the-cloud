import json

import pytest

from services.common.envelope import Envelope, EnvelopeError

PLAN_EXAMPLE = {
    "eventId": "a1b2c3",
    "matchId": "3895232",
    "seq": 1412,
    "matchClock": "63:17",
    "period": 2,
    "type": "Shot",
    "team": "Bayer Leverkusen",
    "player": "Florian Wirtz",
    "location": [104.2, 33.8],
    "details": {"bodyPart": "Right Foot", "shotType": "Open Play", "outcome": "Goal"},
    "emittedAt": "2026-12-20T15:43:17.120Z",
}


def test_round_trip_keeps_every_field():
    envelope = Envelope.from_dict(PLAN_EXAMPLE)
    assert Envelope.from_json(envelope.to_json()) == envelope
    assert json.loads(envelope.to_json()) == PLAN_EXAMPLE


def test_wire_format_uses_camel_case_keys_in_plan_order():
    envelope = Envelope.from_dict(PLAN_EXAMPLE)
    assert list(envelope.to_dict()) == list(PLAN_EXAMPLE)
    assert envelope.match_clock == "63:17"
    assert envelope.clock_seconds == 63 * 60 + 17


def test_optional_fields_default_to_null_and_empty_details():
    minimal = {k: PLAN_EXAMPLE[k] for k in ("eventId", "matchId", "seq", "matchClock", "period")}
    envelope = Envelope.from_dict({**minimal, "type": "Half Start", "team": "Bayer Leverkusen"})
    assert envelope.player is None
    assert envelope.location is None
    assert envelope.details == {}
    assert envelope.to_dict()["emittedAt"] is None


def test_non_ascii_names_survive_the_round_trip():
    envelope = Envelope.from_dict({**PLAN_EXAMPLE, "player": "Josip Stanišić"})
    assert "Stanišić" in envelope.to_json()
    assert Envelope.from_json(envelope.to_json()).player == "Josip Stanišić"


def test_with_emitted_at_returns_a_stamped_copy():
    envelope = Envelope.from_dict({**PLAN_EXAMPLE, "emittedAt": None})
    stamped = envelope.with_emitted_at("2026-12-30T12:00:00.000Z")
    assert stamped.emitted_at == "2026-12-30T12:00:00.000Z"
    assert envelope.emitted_at is None
    assert stamped.event_id == envelope.event_id


@pytest.mark.parametrize("missing", ["eventId", "matchId", "seq", "matchClock", "period", "type"])
def test_missing_required_field_is_rejected(missing):
    data = {k: v for k, v in PLAN_EXAMPLE.items() if k != missing}
    with pytest.raises(EnvelopeError, match=missing):
        Envelope.from_dict(data)


@pytest.mark.parametrize("clock", ["63:7", "6317", "63:60", "", "aa:bb"])
def test_bad_clock_is_rejected(clock):
    with pytest.raises(EnvelopeError, match="matchClock"):
        Envelope.from_dict({**PLAN_EXAMPLE, "matchClock": clock})


@pytest.mark.parametrize("period", [0, 6, "2", None])
def test_bad_period_is_rejected(period):
    with pytest.raises(EnvelopeError, match="period"):
        Envelope.from_dict({**PLAN_EXAMPLE, "period": period})


@pytest.mark.parametrize(
    ("field", "value"),
    [("seq", -1), ("seq", "1412"), ("location", [1.0]), ("location", "104,33"), ("details", [])],
)
def test_bad_values_are_rejected(field, value):
    with pytest.raises(EnvelopeError):
        Envelope.from_dict({**PLAN_EXAMPLE, field: value})


def test_unknown_field_is_rejected():
    with pytest.raises(EnvelopeError, match="unknown"):
        Envelope.from_dict({**PLAN_EXAMPLE, "xg": 0.3})


def test_invalid_json_is_rejected():
    with pytest.raises(EnvelopeError, match="JSON"):
        Envelope.from_json("{not json")
