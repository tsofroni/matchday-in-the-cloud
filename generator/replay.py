"""Replay a converted match in order, at a speed factor, printing every event.

Each event is due at start + offset / speed, measured on a monotonic clock, so small delays do not
add up over 4,000 events. Speed 60 plays 95 minutes of football in about 95 seconds; speed 0 does
not wait at all. Sleep, clock and output are parameters, so tests run instantly.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TextIO

from generator.matchfile import Match
from services.common.envelope import Envelope
from services.common.score import goal_for
from services.common.timeline import match_duration, replay_offsets


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


@dataclass(frozen=True)
class ReplayResult:
    events_emitted: int
    events_printed: int
    computed_score: tuple[int, int]
    official_score: tuple[int, int]

    @property
    def score_matches(self) -> bool:
        return self.computed_score == self.official_score


def format_line(envelope: Envelope, score: tuple[int, int] | None = None) -> str:
    outcome = envelope.details.get("outcome") or envelope.details.get("card") or ""
    if envelope.type == "Substitution" and envelope.details.get("replacement"):
        outcome = f"-> {envelope.details['replacement']}"
    line = (
        f"{envelope.match_clock:>6}  P{envelope.period}  {envelope.type:<16} "
        f"{envelope.team:<20} {envelope.player or '':<28} {outcome}"
    ).rstrip()
    if score is not None:
        line += f"  [{score[0]}-{score[1]}]"
    return line


def replay(
    match: Match,
    speed: float = 60.0,
    *,
    jsonl: bool = False,
    only: Collection[str] | None = None,
    out: TextIO | None = None,
    info: TextIO | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
    now: Callable[[], str] = utc_now_iso,
) -> ReplayResult:
    """Print the match in order. `only` filters what is printed, not the timing."""
    if speed < 0:
        raise ValueError("speed must be 0 (no waiting) or positive")
    out = out or sys.stdout
    # With --jsonl, stdout carries only envelopes; status lines go to stderr.
    info = info or (sys.stderr if jsonl else out)
    wanted = set(only) if only else None

    duration = match_duration(match.events)
    pace = f"{duration / speed:.0f} s at {speed:g}x" if speed else "no waiting"
    print(
        f"KO  {match.home} vs {match.away}, {match.header['matchDate']}, "
        f"{len(match.events)} events, {duration / 60:.1f} min of play, {pace}",
        file=info,
    )

    goals = {match.home: 0, match.away: 0}
    printed = 0
    start = monotonic()
    for envelope, offset in zip(match.events, replay_offsets(match.events), strict=True):
        if speed:
            delay = start + offset / speed - monotonic()
            if delay > 0:
                sleep(delay)
        emitted = envelope.with_emitted_at(now())
        scorer = goal_for(envelope)
        if scorer is not None:
            goals[scorer] += 1
        score = (goals[match.home], goals[match.away])
        if wanted is None or envelope.type in wanted:
            if jsonl:
                print(emitted.to_json(), file=out)
            else:
                print(format_line(envelope, score if scorer else None), file=out)
            out.flush()
            printed += 1

    computed = (goals[match.home], goals[match.away])
    official = match.official_score
    verdict = "" if computed == official else "  MISMATCH"
    print(
        f"FT  {match.home} {computed[0]}-{computed[1]} {match.away} "
        f"(official {official[0]}-{official[1]}){verdict}",
        file=info,
    )
    return ReplayResult(len(match.events), printed, computed, official)
