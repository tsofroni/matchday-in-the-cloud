"""Map raw StatsBomb events to envelopes, keeping only what the pipeline needs.

A raw event carries about 15 top-level keys plus a nested block per event type (freeze frames,
tactics line-ups, related event IDs, ...). The envelope keeps who, what, where and when, plus a
few flat details per type. Everything else is dropped.
"""

from __future__ import annotations

import re
from typing import Any

from generator import statsbomb
from generator.matchfile import Match
from services.common.envelope import Envelope

SOURCE = "StatsBomb Open Data"

KEY_EVENT_TYPES = frozenset(
    {
        "Starting XI",
        "Half Start",
        "Half End",
        "Shot",
        "Own Goal For",
        "Own Goal Against",
        "Substitution",
    }
)

# Type name -> key of its nested block, where it does not follow the snake_case rule.
_BLOCK_KEY_OVERRIDES = {"Goal Keeper": "goalkeeper"}


def block_key(type_name: str) -> str:
    """'Ball Receipt*' -> 'ball_receipt', 'Foul Committed' -> 'foul_committed'."""
    if type_name in _BLOCK_KEY_OVERRIDES:
        return _BLOCK_KEY_OVERRIDES[type_name]
    return re.sub(r"[^a-z0-9]+", "_", type_name.lower()).strip("_")


def _camel(snake: str) -> str:
    head, *rest = snake.split("_")
    return head + "".join(part.capitalize() for part in rest)


def _name(value: Any) -> str | None:
    return value.get("name") if isinstance(value, dict) else None


def _location(value: Any) -> list[float] | None:
    if not isinstance(value, list):
        return None
    return [float(v) for v in value]


def details_for(raw: dict[str, Any]) -> dict[str, Any]:
    type_name = raw["type"]["name"]
    block = raw.get(block_key(type_name)) or {}
    details: dict[str, Any] = {}

    # Generic: every type block may carry an outcome and a sub-type.
    if _name(block.get("outcome")):
        details["outcome"] = _name(block["outcome"])
    if _name(block.get("type")):
        details[_camel(block_key(type_name)) + "Type"] = _name(block["type"])

    if type_name == "Shot":
        details["bodyPart"] = _name(block.get("body_part"))
        details["technique"] = _name(block.get("technique"))
        details["statsbombXg"] = block.get("statsbomb_xg")
        details["endLocation"] = _location(block.get("end_location"))
        if block.get("first_time"):
            details["firstTime"] = True
    elif type_name == "Pass":
        details.setdefault("outcome", "Complete")  # StatsBomb omits the outcome of a good pass
        details["recipient"] = _name(block.get("recipient"))
        details["height"] = _name(block.get("height"))
        details["endLocation"] = _location(block.get("end_location"))
    elif type_name == "Carry":
        details["endLocation"] = _location(block.get("end_location"))
    elif type_name == "Substitution":
        details["replacement"] = _name(block.get("replacement"))
    elif type_name in ("Starting XI", "Tactical Shift"):
        formation = (raw.get("tactics") or {}).get("formation")
        if formation is not None:
            details["formation"] = str(formation)

    if _name(block.get("card")):
        details["card"] = _name(block["card"])
    if raw.get("under_pressure"):
        details["underPressure"] = True
    return {key: value for key, value in details.items() if value is not None}


def to_envelope(raw: dict[str, Any], match_id: str) -> Envelope:
    return Envelope(
        event_id=raw["id"],
        match_id=str(match_id),
        seq=int(raw["index"]),
        match_clock=f"{int(raw['minute']):02d}:{int(raw['second']):02d}",
        period=int(raw["period"]),
        type=raw["type"]["name"],
        team=raw["team"]["name"],
        player=_name(raw.get("player")),
        location=_location(raw.get("location")),
        details=details_for(raw),
    )


def is_key_event(envelope: Envelope) -> bool:
    return envelope.type in KEY_EVENT_TYPES or "card" in envelope.details


def convert_events(raw_events: list[dict[str, Any]], match_id: str) -> list[Envelope]:
    ordered = sorted(raw_events, key=lambda raw: raw["index"])
    return [to_envelope(raw, match_id) for raw in ordered]


def header_from_info(info: dict[str, Any]) -> dict[str, Any]:
    return {
        "matchId": str(info["match_id"]),
        "homeTeam": info["home_team"]["home_team_name"],
        "awayTeam": info["away_team"]["away_team_name"],
        "homeScore": info["home_score"],
        "awayScore": info["away_score"],
        "matchDate": info["match_date"],
        "source": SOURCE,
    }


def convert_match(match_id: str, key_events_only: bool = False) -> Match:
    """Download (or read from cache) one match and convert it."""
    header = header_from_info(statsbomb.match_info(match_id))
    events = convert_events(statsbomb.raw_events(match_id), match_id)
    if key_events_only:
        events = [event for event in events if is_key_event(event)]
    return Match(header=header, events=events)
