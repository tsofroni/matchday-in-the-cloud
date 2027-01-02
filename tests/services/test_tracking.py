"""Synthetic tracking frames: 22 players and the ball, 25 a second, in the normal envelope."""

import json

from services.common.envelope import Envelope
from services.common.tracking import FPS, TrackingMatch, is_tracking, match_clock


def test_same_seed_same_frames():
    first = [f.to_json() for f in TrackingMatch("m", seed=5).frames(2)]
    second = [f.to_json() for f in TrackingMatch("m", seed=5).frames(2)]
    other = [f.to_json() for f in TrackingMatch("m", seed=6).frames(2)]
    assert first == second
    assert first != other


def test_25_frames_a_second_with_22_players_and_the_ball():
    frames = list(TrackingMatch("m", seed=1).frames(1))
    assert len(frames) == FPS == 25
    frame = frames[-1]
    assert is_tracking(frame)
    assert len(frame.details["home"]) == 11 and len(frame.details["away"]) == 11
    assert len(frame.location) == 3  # ball x, y, z
    assert [f.seq for f in frames] == list(range(25))


def test_frames_are_valid_envelopes_and_about_600_bytes():
    for frame in TrackingMatch("load-01", seed=2).frames(4):
        stamped = frame.with_emitted_at("2027-01-02T12:00:00.000Z")
        text = stamped.to_json()
        assert Envelope.from_json(text) == stamped
        assert 450 < len(text.encode()) < 700


def test_positions_stay_on_the_pitch_over_a_long_run():
    match = TrackingMatch("m", seed=9)
    for frame in match.frames(120):
        for _, x, y in frame.details["home"] + frame.details["away"]:
            assert 0 <= x <= 120 and 0 <= y <= 80
        assert frame.location[2] >= 0


def test_event_ids_are_unique_per_match_and_frame():
    ids = {f.event_id for f in TrackingMatch("a", seed=1).frames(2)}
    ids |= {f.event_id for f in TrackingMatch("b", seed=1).frames(2)}
    assert len(ids) == 100


def test_clock_runs_in_seconds_and_switches_period_at_45_minutes():
    assert match_clock(0) == ("00:00", 1)
    assert match_clock(25 * 61) == ("01:01", 1)
    assert match_clock(25 * 45 * 60) == ("45:00", 2)
    assert json.loads(next(TrackingMatch("m").frames(1)).to_json())["type"] == "Tracking"
