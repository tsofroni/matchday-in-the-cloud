"""A converted match on disk: a small header plus the envelopes in order.

{"match": {"matchId", "homeTeam", "awayTeam", "homeScore", "awayScore", "matchDate", "source"},
 "events": [envelope, ...]}

The header score is the official result. Replay and tests compare it with the score computed
from the events, so a converter bug shows up as a mismatch.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from services.common.envelope import Envelope
from services.common.score import final_score

HEADER_KEYS = ("matchId", "homeTeam", "awayTeam", "homeScore", "awayScore", "matchDate", "source")


@dataclass(frozen=True)
class Match:
    header: dict[str, Any]
    events: list[Envelope]

    @property
    def home(self) -> str:
        return self.header["homeTeam"]

    @property
    def away(self) -> str:
        return self.header["awayTeam"]

    @property
    def official_score(self) -> tuple[int, int]:
        return self.header["homeScore"], self.header["awayScore"]

    def computed_score(self) -> tuple[int, int]:
        return final_score(self.events, self.home, self.away)

    def to_dict(self) -> dict[str, Any]:
        return {"match": self.header, "events": [event.to_dict() for event in self.events]}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Match:
        header = data["match"]
        missing = [key for key in HEADER_KEYS if key not in header]
        if missing:
            raise ValueError(f"match header is missing {', '.join(missing)}")
        return cls(header=header, events=[Envelope.from_dict(item) for item in data["events"]])


def save(match: Match, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(match.to_json() + "\n", encoding="utf-8")
    return path


def load(path: Path) -> Match:
    with Path(path).open(encoding="utf-8") as handle:
        return Match.from_dict(json.load(handle))
