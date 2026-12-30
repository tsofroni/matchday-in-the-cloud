"""Command line: python -m generator {matches,convert,stats,replay}.

Examples:
  python -m generator matches
  python -m generator replay --match 3895232 --speed 60
  python -m generator replay --synthetic --seed 7 --speed 0 --only Shot
  python -m generator replay --match 3895232 --speed 0 --jsonl > match.jsonl
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from generator import matchfile, statsbomb
from generator.convert import convert_match
from generator.matchfile import Match
from generator.replay import replay
from generator.synthetic import synthetic_match
from services.common.timeline import match_duration

CONVERTED_DIR = statsbomb.DATA_DIR / "converted"


def converted_path(match_id: str) -> Path:
    return CONVERTED_DIR / f"{match_id}.json"


def load_or_convert(match_id: str) -> Match:
    """Converted match from data/converted/, converting (and downloading) on first use."""
    path = converted_path(match_id)
    if not path.exists():
        print(
            f"Converting match {match_id} (first run downloads it from StatsBomb open data)...",
            file=sys.stderr,
        )
        matchfile.save(convert_match(match_id), path)
    return matchfile.load(path)


def cmd_matches(_: argparse.Namespace) -> int:
    for match in statsbomb.leverkusen_matches():
        print(
            f"{match['match_id']}  {match['match_date']}  week {match['match_week']:>2}  "
            f"{match['home_team']['home_team_name']} {match['home_score']}-{match['away_score']} "
            f"{match['away_team']['away_team_name']}"
        )
    return 0


def cmd_convert(args: argparse.Namespace) -> int:
    match = convert_match(args.match, key_events_only=args.key_events)
    path = matchfile.save(match, Path(args.out) if args.out else converted_path(args.match))
    print(f"Wrote {len(match.events)} events to {path}")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    match = load_or_convert(args.match)
    raw_path = statsbomb.raw_events_path(args.match)
    raw_bytes = raw_path.stat().st_size
    converted_bytes = converted_path(args.match).stat().st_size
    duration = match_duration(match.events)
    home, away = match.computed_score()
    print(f"{match.home} {home}-{away} {match.away}, {match.header['matchDate']}")
    print(f"events:            {len(match.events)}")
    print(f"playing time:      {duration / 60:.1f} min (half-time break skipped)")
    print(f"events per minute: {len(match.events) / (duration / 60):.1f}")
    print(f"replay at 60x:     {duration / 60:.0f} s")
    print(f"raw StatsBomb:     {raw_bytes / 1_000_000:.2f} MB")
    print(
        f"converted:         {converted_bytes / 1_000_000:.2f} MB "
        f"({converted_bytes / raw_bytes:.0%} of raw)"
    )
    print(f"avg envelope:      {converted_bytes / len(match.events):.0f} bytes")
    print("events by type:")
    for type_name, count in Counter(event.type for event in match.events).most_common():
        print(f"  {type_name:<18} {count:>5}")
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    if args.synthetic:
        match = synthetic_match(args.seed)
    elif args.file:
        match = matchfile.load(Path(args.file))
    else:
        match = load_or_convert(args.match)
    only = [name.strip() for name in args.only.split(",")] if args.only else None
    try:
        result = replay(match, args.speed, jsonl=args.jsonl, only=only)
    except KeyboardInterrupt:
        print("\nReplay stopped.", file=sys.stderr)
        return 130
    return 0 if result.score_matches else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m generator",
        description="Matchday in the Cloud: StatsBomb converter, local replay, synthetic matches.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("matches", help="list the Leverkusen 2023/24 Bundesliga matches").set_defaults(
        func=cmd_matches
    )

    convert = sub.add_parser("convert", help="download and convert one match")
    convert.add_argument("--match", default=statsbomb.DEFAULT_MATCH_ID)
    convert.add_argument(
        "--key-events",
        action="store_true",
        help="keep only period markers, shots, goals, cards and substitutions",
    )
    convert.add_argument("--out", help="output path (default data/converted/<id>.json)")
    convert.set_defaults(func=cmd_convert)

    stats = sub.add_parser("stats", help="numbers about one match, for the blog post")
    stats.add_argument("--match", default=statsbomb.DEFAULT_MATCH_ID)
    stats.set_defaults(func=cmd_stats)

    play = sub.add_parser("replay", help="replay a match in order at a speed factor")
    source = play.add_mutually_exclusive_group()
    source.add_argument(
        "--match",
        default=statsbomb.DEFAULT_MATCH_ID,
        help=f"StatsBomb match id (default {statsbomb.DEFAULT_MATCH_ID})",
    )
    source.add_argument("--synthetic", action="store_true", help="generate a random match")
    source.add_argument("--file", help="replay a converted match file")
    play.add_argument("--seed", type=int, default=7, help="seed for --synthetic (default 7)")
    play.add_argument(
        "--speed",
        type=float,
        default=60.0,
        help="1 = real time, 60 = a match in about 95 s, 0 = no waiting",
    )
    play.add_argument(
        "--jsonl",
        action="store_true",
        help="print one envelope per line as JSON (status lines go to stderr)",
    )
    play.add_argument("--only", help="comma-separated event types to print, e.g. Shot,Substitution")
    play.set_defaults(func=cmd_replay)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Player names such as "Stanišić" break the default Windows console encoding.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    if getattr(args, "speed", 0) < 0:
        print("--speed must be 0 or positive", file=sys.stderr)
        return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
