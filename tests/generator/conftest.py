import json
from pathlib import Path

import pytest

from generator import matchfile

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Generator tests never download anything: a real urlopen call fails the test."""

    def refuse(*args, **kwargs):
        raise AssertionError("network access in a unit test")

    monkeypatch.setattr("urllib.request.urlopen", refuse)


@pytest.fixture
def raw_events():
    return json.loads((FIXTURES / "statsbomb_events_small.json").read_text(encoding="utf-8"))


@pytest.fixture
def match_small():
    return matchfile.load(FIXTURES / "match_small.json")
