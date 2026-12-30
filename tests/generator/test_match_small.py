"""The recorded fixture: Bayer Leverkusen 3-0 Bayern Munich, key events only."""

from services.common.score import goal_for
from services.common.timeline import match_duration, replay_offsets


def test_header(match_small):
    assert match_small.header["matchId"] == "3895232"
    assert (match_small.home, match_small.away) == ("Bayer Leverkusen", "Bayern Munich")
    assert match_small.header["source"] == "StatsBomb Open Data"


def test_events_are_in_order(match_small):
    seqs = [event.seq for event in match_small.events]
    assert seqs == sorted(set(seqs)), "seq must be strictly increasing"
    offsets = replay_offsets(match_small.events)
    assert offsets == sorted(offsets), "replay offsets must never go backwards"


def test_computed_score_matches_the_official_result(match_small):
    assert match_small.computed_score() == match_small.official_score == (3, 0)


def test_goals(match_small):
    goals = [(e.match_clock, e.player) for e in match_small.events if goal_for(e)]
    assert goals == [
        ("17:35", "Josip Stanišić"),
        ("49:03", "Alejandro Grimaldo García"),
        ("94:38", "Jeremie Frimpong"),
    ]


def test_both_halves_and_about_98_minutes_of_play(match_small):
    assert {event.period for event in match_small.events} == {1, 2}
    assert 97 * 60 < match_duration(match_small.events) < 98 * 60
