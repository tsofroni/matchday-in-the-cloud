import io
import json

import pytest

from generator.replay import format_line, replay
from services.common.envelope import Envelope
from services.common.timeline import match_duration


class FakeClock:
    """Monotonic clock that only moves when the replay sleeps."""

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def run(match, speed=60.0, **kwargs):
    clock = FakeClock()
    out, info = io.StringIO(), io.StringIO()
    result = replay(
        match,
        speed,
        out=out,
        info=info,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
        now=lambda: "2026-12-30T12:00:00.000Z",
        **kwargs,
    )
    return result, out.getvalue().splitlines(), info.getvalue().splitlines(), clock


def test_total_wait_is_match_duration_divided_by_speed(match_small):
    result, _, _, clock = run(match_small, speed=60)
    assert clock.now - 1000.0 == pytest.approx(match_duration(match_small.events) / 60)
    assert 97 < clock.now - 1000.0 < 98  # about 95 s, as in the phase's "done when"
    assert result.events_emitted == len(match_small.events)


def test_speed_zero_never_sleeps(match_small):
    _, _, _, clock = run(match_small, speed=0)
    assert clock.sleeps == []


def test_negative_speed_is_rejected(match_small):
    with pytest.raises(ValueError):
        run(match_small, speed=-1)


def test_prints_every_event_and_the_full_time_line(match_small):
    result, lines, info, _ = run(match_small, speed=0)
    assert len(lines) == len(match_small.events)
    assert info[0].startswith("KO  Bayer Leverkusen vs Bayern Munich, 2024-02-10, 47 events")
    assert info[-1] == "FT  Bayer Leverkusen 3-0 Bayern Munich (official 3-0)"
    assert result.score_matches
    goal_lines = [line for line in lines if line.endswith("]")]
    assert [line[-5:] for line in goal_lines] == ["[1-0]", "[2-0]", "[3-0]"]


def test_only_filters_output_but_not_timing(match_small):
    result, lines, _, clock = run(match_small, speed=60, only={"Substitution"})
    assert len([line for line in lines if "Substitution" in line]) == 9
    assert result.events_printed == 9
    assert clock.now - 1000.0 == pytest.approx(match_duration(match_small.events) / 60)


def test_jsonl_prints_only_envelopes_with_emitted_at(match_small):
    _, lines, info, _ = run(match_small, speed=0, jsonl=True)
    envelopes = [Envelope.from_json(line) for line in lines]
    assert len(envelopes) == len(match_small.events)
    assert all(e.emitted_at == "2026-12-30T12:00:00.000Z" for e in envelopes)
    assert [e.seq for e in envelopes] == [e.seq for e in match_small.events]
    assert info[-1].startswith("FT  ")
    json.loads(lines[0])


def test_mismatch_with_official_score_is_reported(match_small):
    header = {**match_small.header, "homeScore": 2}
    broken = type(match_small)(header=header, events=match_small.events)
    result, _, info, _ = run(broken, speed=0)
    assert not result.score_matches
    assert info[-1].endswith("MISMATCH")


def test_format_line():
    envelope = Envelope(
        event_id="x",
        match_id="m",
        seq=1,
        match_clock="63:17",
        period=2,
        type="Shot",
        team="Bayer Leverkusen",
        player="Florian Wirtz",
        details={"outcome": "Goal"},
    )
    line = format_line(envelope, (2, 0))
    assert line.split() == ["63:17", "P2", "Shot", "Bayer", "Leverkusen", "Florian", "Wirtz",
                            "Goal", "[2-0]"]  # fmt: skip
