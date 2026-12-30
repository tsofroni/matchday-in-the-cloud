"""Download StatsBomb open data (https://github.com/statsbomb/open-data) with a local cache.

Only the standard library is used: the files are plain JSON on GitHub, and nested dicts map
straight onto the envelope. Raw files are cached under data/raw/, which is git-ignored, because
the raw data dump must never be committed.
"""

from __future__ import annotations

import json
import os
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

BASE_URL = "https://raw.githubusercontent.com/statsbomb/open-data/master/data/"
USER_AGENT = "matchday-in-the-cloud-generator"
TIMEOUT_SECONDS = 30

BUNDESLIGA_COMPETITION_ID = 9
SEASON_2023_24_ID = 281
DEFAULT_MATCH_ID = "3895232"  # Bayer Leverkusen 3-0 Bayern Munich, 10 Feb 2024
SECOND_MATCH_ID = "3895074"  # Bayern Munich 2-2 Bayer Leverkusen, 15 Sep 2023

REPO_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = REPO_ROOT / "data"
RAW_DIR = DATA_DIR / "raw"


def fetch_json(path: str, cache_dir: Path = RAW_DIR) -> Any:
    """Return the parsed JSON at BASE_URL + path, downloading it only once."""
    cached = cache_dir / path
    if not cached.exists():
        url = BASE_URL + path
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read()
        json.loads(body)  # never cache a broken download
        _atomic_write(cached, body)
    with cached.open(encoding="utf-8") as handle:
        return json.load(handle)


def _atomic_write(target: Path, body: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=target.parent, suffix=".part")
    try:
        with os.fdopen(handle, "wb") as temp:
            temp.write(body)
        os.replace(temp_name, target)
    except BaseException:
        Path(temp_name).unlink(missing_ok=True)
        raise


def leverkusen_matches(cache_dir: Path = RAW_DIR) -> list[dict[str, Any]]:
    """All 34 Bundesliga 2023/24 matches of Bayer Leverkusen, in date order."""
    matches = fetch_json(
        f"matches/{BUNDESLIGA_COMPETITION_ID}/{SEASON_2023_24_ID}.json", cache_dir=cache_dir
    )
    return sorted(matches, key=lambda match: (match["match_date"], match["kick_off"] or ""))


def match_info(match_id: str, cache_dir: Path = RAW_DIR) -> dict[str, Any]:
    for match in leverkusen_matches(cache_dir=cache_dir):
        if str(match["match_id"]) == str(match_id):
            return match
    raise KeyError(f"match {match_id} is not in the Bundesliga 2023/24 open data")


def raw_events(match_id: str, cache_dir: Path = RAW_DIR) -> list[dict[str, Any]]:
    return fetch_json(f"events/{match_id}.json", cache_dir=cache_dir)


def raw_events_path(match_id: str, cache_dir: Path = RAW_DIR) -> Path:
    return cache_dir / "events" / f"{match_id}.json"
