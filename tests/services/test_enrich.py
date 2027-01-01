"""Enrichment and key events: pure functions, no AWS."""

from datetime import UTC, datetime

import pytest

from services.common.envelope import Envelope
from services.common.key_events import is_key_event
from services.common.xg import load_default_model
from services.processor.enrich import UnknownTeamError, enrich, lag_ms
from services.processor.state import counter_increments, counter_names, status_after

HEADER = {"matchId": "m1", "homeTeam": "Home FC", "awayTeam": "Away United"}
NOW = datetime(2026, 12, 31, 12, 0, 1, 250000, tzinfo=UTC)


def envelope(type_: str, team: str = "Home FC", **kwargs) -> Envelope:
    return Envelope(
        event_id=kwargs.pop("event_id", "e1"),
        match_id="m1",
        seq=kwargs.pop("seq", 10),
        match_clock=kwargs.pop("match_clock", "12:34"),
        period=kwargs.pop("period", 1),
        type=type_,
        team=team,
        **kwargs,
    )


@pytest.mark.parametrize(
    ("type_", "details", "expected"),
    [
        ("Shot", {}, True),
        ("Own Goal For", {}, True),
        ("Substitution", {}, True),
        ("Half End", {}, True),
        ("Foul Committed", {"card": "Yellow Card"}, True),
        ("Foul Committed", {}, False),
        ("Pass", {"outcome": "Complete"}, False),
    ],
)
def test_key_events(type_, details, expected):
    assert is_key_event(envelope(type_, details=details)) is expected


def test_side_and_opponent():
    enriched = enrich(envelope("Pass", team="Away United"), HEADER, NOW)
    assert (enriched["side"], enriched["opponent"]) == ("away", "Home FC")
    assert enriched["isGoal"] is False
    assert enriched["scoringSide"] is None
    assert "onTarget" not in enriched


def test_goal_and_on_target():
    enriched = enrich(envelope("Shot", details={"outcome": "Goal"}), HEADER, NOW)
    assert enriched["isGoal"] is True
    assert enriched["scoringSide"] == "home"
    assert enriched["onTarget"] is True
    assert enrich(envelope("Shot", details={"outcome": "Off T"}), HEADER, NOW)["onTarget"] is False


def test_own_goal_counts_for_the_team_of_the_own_goal_for_event():
    against = enrich(envelope("Own Goal Against", team="Home FC"), HEADER, NOW)
    credited = enrich(envelope("Own Goal For", team="Away United"), HEADER, NOW)
    assert against["isGoal"] is False
    assert (credited["isGoal"], credited["scoringSide"]) == (True, "away")


def test_shootout_kick_is_no_goal():
    kick = enrich(envelope("Shot", period=5, details={"outcome": "Goal"}), HEADER, NOW)
    assert kick["isGoal"] is False
    assert "homeShots" not in counter_names(kick)


def test_unknown_team_is_rejected():
    with pytest.raises(UnknownTeamError):
        enrich(envelope("Pass", team="Somebody Else"), HEADER, NOW)


def test_lag_from_emitted_at():
    assert lag_ms("2026-12-31T12:00:01.000Z", NOW) == 250.0
    assert lag_ms(None, NOW) is None
    enriched = enrich(envelope("Pass", emitted_at="2026-12-31T12:00:00.900Z"), HEADER, NOW)
    assert enriched["lagMs"] == 350.0
    assert enriched["processedAt"] == "2026-12-31T12:00:01.250Z"


def test_counters_per_event():
    shot = enrich(envelope("Shot", details={"outcome": "Saved"}), HEADER, NOW)
    assert counter_names(shot) == ["keyEvents", "homeShots", "homeShotsOnTarget"]
    red = enrich(envelope("Bad Behaviour", details={"card": "Second Yellow"}), HEADER, NOW)
    assert counter_names(red) == ["keyEvents", "homeRedCards"]
    own = enrich(envelope("Own Goal For", team="Away United"), HEADER, NOW)
    assert counter_names(own) == ["keyEvents", "awayGoals"]


def test_shots_get_xg_and_add_it_to_the_side_total():
    model = load_default_model()
    shot = envelope(
        "Shot",
        location=[110.0, 40.0],
        details={"outcome": "Saved", "shotType": "Open Play", "bodyPart": "Right Foot"},
    )
    enriched = enrich(shot, HEADER, NOW, model)
    assert 0 < enriched["xg"] < 1
    assert counter_increments(enriched)["homeXg"] == enriched["xg"]
    assert counter_increments(enriched)["homeShots"] == 1


def test_no_xg_without_a_model_or_in_the_shootout():
    model = load_default_model()
    shot = envelope("Shot", location=[108.0, 40.0], details={"shotType": "Penalty"})
    assert "xg" not in enrich(shot, HEADER, NOW)
    kick = enrich(
        envelope("Shot", period=5, location=[108.0, 40.0], details={"shotType": "Penalty"}),
        HEADER,
        NOW,
        model,
    )
    assert kick["xg"] is None
    assert "homeXg" not in counter_increments(kick)


def test_status_after_period_markers():
    assert status_after(enrich(envelope("Half Start"), HEADER, NOW)) == "Live"
    assert status_after(enrich(envelope("Half End", period=1), HEADER, NOW)) == "Half time"
    assert status_after(enrich(envelope("Half End", period=2), HEADER, NOW)) == "Full time"
    assert status_after(enrich(envelope("Shot"), HEADER, NOW)) is None
