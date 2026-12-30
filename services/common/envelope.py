"""The event envelope: the one format every part of the pipeline depends on.

A converted StatsBomb event and a synthetic event look the same, so downstream code (publisher,
processor, fan page) never needs to know where a match came from. Change this format only on
purpose, together with a test (see docs/adr/0002-event-envelope.md).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, replace
from typing import Any

CLOCK_PATTERN = re.compile(r"^\d{2,3}:[0-5]\d$")
VALID_PERIODS = range(1, 6)  # 1-2 halves, 3-4 extra time, 5 penalty shoot-out

# camelCase wire name -> dataclass attribute
_WIRE_FIELDS = {
    "eventId": "event_id",
    "matchId": "match_id",
    "seq": "seq",
    "matchClock": "match_clock",
    "period": "period",
    "type": "type",
    "team": "team",
    "player": "player",
    "location": "location",
    "details": "details",
    "emittedAt": "emitted_at",
}
_REQUIRED = ("eventId", "matchId", "seq", "matchClock", "period", "type", "team")


class EnvelopeError(ValueError):
    """Raised when data does not form a valid envelope."""


@dataclass(frozen=True)
class Envelope:
    event_id: str
    match_id: str
    seq: int
    match_clock: str
    period: int
    type: str
    team: str
    player: str | None = None
    location: list[float] | None = None
    details: dict[str, Any] = field(default_factory=dict)
    emitted_at: str | None = None

    def __post_init__(self) -> None:
        _validate(self)

    @property
    def clock_seconds(self) -> int:
        """Match clock in seconds, e.g. "63:17" -> 3797."""
        minutes, seconds = self.match_clock.split(":")
        return int(minutes) * 60 + int(seconds)

    def with_emitted_at(self, timestamp: str) -> Envelope:
        """Copy of this envelope stamped with the time it was emitted."""
        return replace(self, emitted_at=timestamp)

    def to_dict(self) -> dict[str, Any]:
        return {wire: getattr(self, attr) for wire, attr in _WIRE_FIELDS.items()}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Envelope:
        if not isinstance(data, dict):
            raise EnvelopeError(f"envelope must be an object, got {type(data).__name__}")
        missing = [key for key in _REQUIRED if key not in data]
        if missing:
            raise EnvelopeError(f"envelope is missing {', '.join(missing)}")
        unknown = sorted(set(data) - set(_WIRE_FIELDS))
        if unknown:
            raise EnvelopeError(f"envelope has unknown fields {', '.join(unknown)}")
        values = {attr: data[wire] for wire, attr in _WIRE_FIELDS.items() if wire in data}
        if values.get("details") is None:
            values["details"] = {}
        return cls(**values)

    @classmethod
    def from_json(cls, text: str) -> Envelope:
        try:
            data = json.loads(text)
        except json.JSONDecodeError as error:
            raise EnvelopeError(f"envelope is not valid JSON: {error}") from error
        return cls.from_dict(data)


def _validate(envelope: Envelope) -> None:
    for name in ("event_id", "match_id", "type", "team"):
        value = getattr(envelope, name)
        if not isinstance(value, str) or not value:
            raise EnvelopeError(f"{name} must be a non-empty string")
    if not isinstance(envelope.seq, int) or isinstance(envelope.seq, bool) or envelope.seq < 0:
        raise EnvelopeError("seq must be a non-negative integer")
    if not isinstance(envelope.match_clock, str) or not CLOCK_PATTERN.match(envelope.match_clock):
        raise EnvelopeError(f"matchClock must look like MM:SS, got {envelope.match_clock!r}")
    if not isinstance(envelope.period, int) or envelope.period not in VALID_PERIODS:
        raise EnvelopeError(f"period must be 1-5, got {envelope.period!r}")
    if envelope.player is not None and not isinstance(envelope.player, str):
        raise EnvelopeError("player must be a string or null")
    if envelope.location is not None and (
        not isinstance(envelope.location, list)
        or len(envelope.location) not in (2, 3)
        or not all(
            isinstance(v, int | float) and not isinstance(v, bool) for v in envelope.location
        )
    ):
        raise EnvelopeError("location must be a list of 2 or 3 numbers or null")
    if not isinstance(envelope.details, dict):
        raise EnvelopeError("details must be an object")
    if envelope.emitted_at is not None and not isinstance(envelope.emitted_at, str):
        raise EnvelopeError("emittedAt must be a string or null")
