"""Turn match clocks into replay offsets.

StatsBomb's clock is cumulative: the second half starts at 45:00, extra time at 90:00 and 105:00.
First-half stoppage time therefore overlaps the start of the second half (46:58 vs 45:00).
Here each period runs from its own start clock, and periods are stacked one after another:
stoppage time is kept, and the half-time break is skipped.
"""

from __future__ import annotations

from collections.abc import Sequence

from services.common.envelope import Envelope

PERIOD_START_MINUTE = {1: 0, 2: 45, 3: 90, 4: 105, 5: 120}


def period_start_seconds(period: int) -> int:
    return PERIOD_START_MINUTE[period] * 60


def replay_offsets(envelopes: Sequence[Envelope]) -> list[float]:
    """Seconds from kick-off at which each event should be emitted, in input order."""
    durations: dict[int, int] = {}
    for envelope in envelopes:
        played = max(0, envelope.clock_seconds - period_start_seconds(envelope.period))
        durations[envelope.period] = max(durations.get(envelope.period, 0), played)

    period_offset: dict[int, int] = {}
    total = 0
    for period in sorted(durations):
        period_offset[period] = total
        total += durations[period]

    offsets: list[float] = []
    for envelope in envelopes:
        played = max(0, envelope.clock_seconds - period_start_seconds(envelope.period))
        offsets.append(float(period_offset[envelope.period] + played))
    return offsets


def match_duration(envelopes: Sequence[Envelope]) -> float:
    """Playing time of the match in seconds, half-time break excluded."""
    offsets = replay_offsets(envelopes)
    return max(offsets, default=0.0)
