"""Download every shot of the men's matches in StatsBomb open data, without keeping the raw files.

    python -m model.download_shots            # all men's competitions (about 10 GB streamed)
    python -m model.download_shots --limit 20 # a quick sample

Each match's event file (several MB) is downloaded into memory, its shots are converted to the
event envelope with the same converter the replay uses, and only those shots are written to
data/shots/matches/<matchId>.jsonl (a few KB). data/ is git-ignored: the raw data dump must never be
committed. Matches already downloaded are skipped, so an interrupted run can simply be restarted.

Data: StatsBomb open data, https://github.com/statsbomb/open-data (credit StatsBomb when using it).
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from generator import statsbomb
from generator.convert import to_envelope
from services.common.envelope import EnvelopeError

SHOTS_DIR = statsbomb.DATA_DIR / "shots"
MATCHES_DIR = SHOTS_DIR / "matches"
WORKERS = 8


@dataclass(frozen=True)
class MatchRef:
    match_id: str
    competition: str
    season: str
    home_team: str
    away_team: str
    match_date: str


def fetch_uncached(path: str) -> tuple[Any, int]:
    """Parsed JSON at BASE_URL + path and its size in bytes; nothing is written to disk."""
    request = urllib.request.Request(
        statsbomb.BASE_URL + path, headers={"User-Agent": statsbomb.USER_AGENT}
    )
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                body = response.read()
            return json.loads(body), len(body)
        except (OSError, json.JSONDecodeError):
            if attempt == 3:
                raise
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


def men_competitions(competitions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [c for c in competitions if c.get("competition_gender") == "male"]


def match_refs(competition: dict[str, Any], matches: list[dict[str, Any]]) -> list[MatchRef]:
    return [
        MatchRef(
            match_id=str(m["match_id"]),
            competition=competition["competition_name"],
            season=competition["season_name"],
            home_team=m["home_team"]["home_team_name"],
            away_team=m["away_team"]["away_team_name"],
            match_date=m["match_date"],
        )
        for m in matches
    ]


def shot_records(raw_events: list[dict[str, Any]], ref: MatchRef) -> tuple[list[dict], int]:
    """Shots of one match as envelope dicts plus match context; and the number skipped."""
    records, skipped = [], 0
    for raw in raw_events:
        if raw.get("type", {}).get("name") != "Shot":
            continue
        try:
            envelope = to_envelope(raw, ref.match_id)
        except (EnvelopeError, KeyError, TypeError, ValueError):
            skipped += 1
            continue
        records.append(
            {
                "envelope": envelope.to_dict(),
                "competition": ref.competition,
                "season": ref.season,
                "homeTeam": ref.home_team,
                "awayTeam": ref.away_team,
                "matchDate": ref.match_date,
            }
        )
    return records, skipped


def write_match(records: list[dict], target: Path) -> None:
    body = "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records).encode("utf-8")
    statsbomb._atomic_write(target, body)


def download_match(ref: MatchRef, out_dir: Path) -> tuple[int, int, int]:
    """Returns (shots written, shots skipped, bytes downloaded)."""
    raw, size = fetch_uncached(f"events/{ref.match_id}.json")
    records, skipped = shot_records(raw, ref)
    write_match(records, out_dir / f"{ref.match_id}.jsonl")
    return len(records), skipped, size


def all_refs() -> list[MatchRef]:
    competitions, _ = fetch_uncached("competitions.json")
    refs: dict[str, MatchRef] = {}
    for competition in men_competitions(competitions):
        matches, _ = fetch_uncached(
            f"matches/{competition['competition_id']}/{competition['season_id']}.json"
        )
        for ref in match_refs(competition, matches):
            refs.setdefault(ref.match_id, ref)
    return list(refs.values())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--limit", type=int, help="download at most this many new matches")
    parser.add_argument("--out", type=Path, default=MATCHES_DIR)
    args = parser.parse_args(argv)

    refs = all_refs()
    todo = [r for r in refs if not (args.out / f"{r.match_id}.jsonl").exists()]
    if args.limit is not None:
        todo = todo[: args.limit]
    print(f"{len(refs)} men's matches in the open data; {len(todo)} still to download.")

    shots = skipped = size = failed = 0
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        futures = {pool.submit(download_match, ref, args.out): ref for ref in todo}
        for done, future in enumerate(as_completed(futures), start=1):
            try:
                written, skip, nbytes = future.result()
            except Exception as error:  # noqa: BLE001 - report and keep going; rerun resumes
                failed += 1
                print(f"  match {futures[future].match_id} failed: {error}", file=sys.stderr)
                continue
            shots, skipped, size = shots + written, skipped + skip, size + nbytes
            if done % 100 == 0 or done == len(todo):
                minutes = (time.monotonic() - started) / 60
                print(
                    f"  {done}/{len(todo)} matches, {shots} shots, "
                    f"{size / 1e9:.2f} GB streamed, {minutes:.1f} min"
                )
    print(
        f"Done: {shots} shots written, {skipped} skipped, {failed} matches failed, "
        f"{size / 1e9:.2f} GB streamed. Files in {args.out}."
    )
    if failed:
        print("Run the command again to retry the failed matches.")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
