import io
import json

import pytest

from generator import statsbomb


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_first_call_downloads_and_caches_second_call_reads_cache(tmp_path, monkeypatch):
    calls = []

    def fake_urlopen(request, timeout):
        calls.append((request.full_url, request.get_header("User-agent"), timeout))
        return FakeResponse(json.dumps([{"index": 1}]).encode())

    monkeypatch.setattr(statsbomb.urllib.request, "urlopen", fake_urlopen)

    assert statsbomb.fetch_json("events/1.json", cache_dir=tmp_path) == [{"index": 1}]
    assert statsbomb.fetch_json("events/1.json", cache_dir=tmp_path) == [{"index": 1}]

    assert calls == [(statsbomb.BASE_URL + "events/1.json", statsbomb.USER_AGENT, 30)]
    assert (tmp_path / "events" / "1.json").exists()
    assert not list(tmp_path.rglob("*.part"))


def test_broken_download_is_not_cached(tmp_path, monkeypatch):
    monkeypatch.setattr(
        statsbomb.urllib.request, "urlopen", lambda request, timeout: FakeResponse(b"<html>")
    )
    with pytest.raises(json.JSONDecodeError):
        statsbomb.fetch_json("events/2.json", cache_dir=tmp_path)
    assert not list(tmp_path.rglob("*"))


def test_match_info_finds_a_match_in_the_cached_season(tmp_path):
    season = tmp_path / "matches" / "9" / "281.json"
    season.parent.mkdir(parents=True)
    season.write_text(
        json.dumps(
            [
                {"match_id": 2, "match_date": "2024-02-10", "kick_off": "19:30:00.000"},
                {"match_id": 1, "match_date": "2023-08-18", "kick_off": None},
            ]
        ),
        encoding="utf-8",
    )
    assert [m["match_id"] for m in statsbomb.leverkusen_matches(cache_dir=tmp_path)] == [1, 2]
    assert statsbomb.match_info("2", cache_dir=tmp_path)["match_date"] == "2024-02-10"
    with pytest.raises(KeyError):
        statsbomb.match_info("3", cache_dir=tmp_path)
