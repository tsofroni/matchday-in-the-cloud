from generator.convert import block_key, convert_events, header_from_info, is_key_event
from services.common.envelope import Envelope
from services.common.score import final_score


def by_id(envelopes):
    return {envelope.event_id: envelope for envelope in envelopes}


def test_every_raw_event_becomes_a_valid_envelope_in_index_order(raw_events):
    envelopes = convert_events(list(reversed(raw_events)), "m1")
    assert len(envelopes) == len(raw_events)
    assert [e.seq for e in envelopes] == sorted(raw["index"] for raw in raw_events)
    assert all(e.match_id == "m1" for e in envelopes)
    for envelope in envelopes:
        assert Envelope.from_json(envelope.to_json()) == envelope


def test_clock_is_cumulative_and_zero_padded(raw_events):
    events = by_id(convert_events(raw_events, "m1"))
    assert events["e-06"].match_clock == "00:03"
    assert events["e-14"].match_clock == "46:58"
    assert events["e-16"].match_clock == "45:00"
    assert events["e-16"].period == 2


def test_shot_details(raw_events):
    goal = by_id(convert_events(raw_events, "m1"))["e-10"]
    assert goal.type == "Shot"
    assert goal.team == "Home Town"
    assert goal.player == "Forward Home"
    assert goal.location == [108.2, 33.8]
    assert goal.details == {
        "outcome": "Goal",
        "shotType": "Open Play",
        "bodyPart": "Right Foot",
        "technique": "Normal",
        "statsbombXg": 0.21,
        "endLocation": [120.0, 38.1, 0.4],
        "firstTime": True,
    }


def test_pass_outcome_defaults_to_complete(raw_events):
    events = by_id(convert_events(raw_events, "m1"))
    assert events["e-05"].details == {
        "outcome": "Complete",
        "passType": "Kick Off",
        "recipient": "Back Home",
        "height": "Ground Pass",
        "endLocation": [27.8, 46.4],
    }
    assert events["e-08"].details["outcome"] == "Incomplete"


def test_other_types(raw_events):
    events = by_id(convert_events(raw_events, "m1"))
    assert events["e-01"].details == {"formation": "3421"}
    assert events["e-07"].details == {"endLocation": [35.2, 50.0], "underPressure": True}
    assert events["e-09"].details == {"duelType": "Aerial Lost"}
    assert events["e-12"].details == {"outcome": "Success", "goalkeeperType": "Shot Saved"}
    assert events["e-13"].details == {"card": "Yellow Card"}
    assert events["e-18"].details == {"outcome": "Tactical", "replacement": "Sub Away"}
    assert events["e-21"].details == {"card": "Yellow Card"}
    assert events["e-03"].player is None
    assert events["e-03"].location is None


def test_dropped_fields_are_gone(raw_events):
    text = "".join(envelope.to_json() for envelope in convert_events(raw_events, "m1"))
    for dropped in (
        "freeze_frame",
        "related_events",
        "key_pass_id",
        "lineup",
        "possession",
        'id":1',
    ):
        assert dropped not in text


def test_score_from_converted_events_counts_the_own_goal(raw_events):
    envelopes = convert_events(raw_events, "m1")
    assert final_score(envelopes, "Home Town", "Away City") == (2, 0)


def test_key_events_keep_markers_shots_cards_and_substitutions(raw_events):
    kept = {e.event_id for e in convert_events(raw_events, "m1") if is_key_event(e)}
    assert kept == {
        "e-01", "e-02", "e-03", "e-04", "e-10", "e-11", "e-13", "e-14", "e-15",
        "e-16", "e-17", "e-18", "e-19", "e-20", "e-21", "e-22", "e-23",
    }  # fmt: skip


def test_block_key():
    assert block_key("Ball Receipt*") == "ball_receipt"
    assert block_key("Foul Committed") == "foul_committed"
    assert block_key("Goal Keeper") == "goalkeeper"
    assert block_key("50/50") == "50_50"


def test_header_from_match_info():
    info = {
        "match_id": 3895232,
        "match_date": "2024-02-10",
        "home_team": {"home_team_name": "Bayer Leverkusen"},
        "away_team": {"away_team_name": "Bayern Munich"},
        "home_score": 3,
        "away_score": 0,
    }
    assert header_from_info(info) == {
        "matchId": "3895232",
        "homeTeam": "Bayer Leverkusen",
        "awayTeam": "Bayern Munich",
        "homeScore": 3,
        "awayScore": 0,
        "matchDate": "2024-02-10",
        "source": "StatsBomb Open Data",
    }
