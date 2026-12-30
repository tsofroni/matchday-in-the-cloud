import pytest

from services.common.envelope import Envelope
from services.common.score import final_score, goal_for
from services.common.timeline import match_duration, replay_offsets


def event(clock, period, type_="Pass", team="Home", **details):
    return Envelope(
        event_id=f"{period}-{clock}-{type_}",
        match_id="m1",
        seq=0,
        match_clock=clock,
        period=period,
        type=type_,
        team=team,
        details=details,
    )


def test_half_time_break_is_skipped_and_stoppage_time_kept():
    events = [
        event("00:00", 1, "Half Start"),
        event("46:58", 1, "Half End"),  # 1:58 of first-half stoppage time
        event("45:00", 2, "Half Start"),
        event("50:00", 2),
        event("95:41", 2, "Half End"),
    ]
    assert replay_offsets(events) == [0.0, 2818.0, 2818.0, 3118.0, 2818.0 + 3041.0]
    assert match_duration(events) == pytest.approx(5859.0)  # 97.7 minutes of play


def test_offsets_never_go_backwards_across_periods():
    events = [event("47:30", 1), event("45:00", 2), event("45:10", 2)]
    offsets = replay_offsets(events)
    assert offsets == sorted(offsets)


def test_extra_time_periods_stack_after_the_second_half():
    events = [event("45:00", 1), event("90:00", 2), event("100:00", 3), event("105:00", 4)]
    assert replay_offsets(events) == [2700.0, 5400.0, 6000.0, 6000.0]


def test_shot_goal_counts_for_the_shooting_team():
    assert goal_for(event("17:35", 1, "Shot", "Home", outcome="Goal")) == "Home"
    assert goal_for(event("17:35", 1, "Shot", "Home", outcome="Saved")) is None


def test_own_goal_is_credited_once_to_the_benefiting_team():
    against = event("67:05", 2, "Own Goal Against", "Away")
    for_ = event("67:05", 2, "Own Goal For", "Home")
    assert goal_for(against) is None
    assert goal_for(for_) == "Home"
    assert final_score([against, for_], "Home", "Away") == (1, 0)


def test_shootout_kicks_are_not_goals():
    kick = event("120:00", 5, "Shot", "Away", outcome="Goal")
    assert goal_for(kick) is None
    assert final_score([kick], "Home", "Away") == (0, 0)


def test_goal_for_unknown_team_is_an_error():
    with pytest.raises(ValueError, match="unknown team"):
        final_score([event("10:00", 1, "Shot", "Elsewhere", outcome="Goal")], "Home", "Away")
