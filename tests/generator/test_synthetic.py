from collections import Counter

import pytest

from generator.synthetic import AWAY, HOME, synthetic_match
from services.common.envelope import Envelope
from services.common.timeline import match_duration, replay_offsets


@pytest.fixture(scope="module")
def match():
    return synthetic_match(7)


def test_same_seed_gives_the_same_match(match):
    assert synthetic_match(7).to_json() == match.to_json()
    assert synthetic_match(8).to_json() != match.to_json()


def test_size_and_shape_are_plausible(match):
    assert 3000 <= len(match.events) <= 3800
    types = Counter(event.type for event in match.events)
    assert 12 <= types["Shot"] <= 40
    assert types["Pass"] > 900
    assert types["Half Start"] == types["Half End"] == 4
    assert types["Starting XI"] == 2
    assert 85 * 60 < match_duration(match.events) < 105 * 60


def test_every_event_is_a_valid_envelope(match):
    for event in match.events:
        assert Envelope.from_json(event.to_json()) == event
        assert event.match_id == "synthetic-7"
        assert event.team in (HOME, AWAY)
    assert len({event.event_id for event in match.events}) == len(match.events)


def test_events_are_in_order(match):
    assert [event.seq for event in match.events] == list(range(1, len(match.events) + 1))
    offsets = replay_offsets(match.events)
    assert offsets == sorted(offsets)


@pytest.mark.parametrize("seed", range(10))
def test_header_score_equals_computed_score(seed):
    match = synthetic_match(seed)
    assert match.computed_score() == match.official_score


def test_substitutions_bring_on_bench_players(match):
    subs = [event for event in match.events if event.type == "Substitution"]
    assert 6 <= len(subs) <= 10
    assert all(event.period == 2 and event.details["replacement"] for event in subs)
