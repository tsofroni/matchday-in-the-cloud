"""What the fan page gets: one small shape for key events and match state, live or catch-up.

The processor publishes these to the AppSync Events channel /matches/{matchId}; the catch-up
Lambda returns the same shapes for a browser that joins late. The page therefore has one code
path for both, and merges events by eventId (a message may repeat events it already has).
"""

from __future__ import annotations

from typing import Any

CHANNEL_NAMESPACE = "matches"

# Detail fields the page shows; everything else (locations, StatsBomb xG, ...) stays server-side.
_DETAIL_FIELDS = ("outcome", "card", "replacement", "shotType")
_STATE_COUNTERS = ("Goals", "Shots", "ShotsOnTarget", "Xg", "YellowCards", "RedCards")


def channel_for(match_id: str) -> str:
    return f"/{CHANNEL_NAMESPACE}/{match_id}"


def live_event(item: dict[str, Any]) -> dict[str, Any]:
    """A stored or freshly enriched key event, reduced to what the fan page needs."""
    details = item.get("details") or {}
    event = {
        "eventId": item["eventId"],
        "seq": item["seq"],
        "matchClock": item["matchClock"],
        "period": item["period"],
        "type": item["type"],
        "team": item["team"],
        "side": item.get("side"),
        "player": item.get("player"),
        "isGoal": bool(item.get("isGoal")),
        "scoringSide": item.get("scoringSide"),
        "onTarget": item.get("onTarget"),
        "xg": item.get("xg"),
        "emittedAt": item.get("emittedAt"),
        # A goal's one-line AI commentary (Phase 6, ADR 0008), once the commentary Lambda wrote it.
        "commentary": item.get("commentary"),
        **{key: details[key] for key in _DETAIL_FIELDS if key in details},
    }
    return {key: value for key, value in event.items() if value is not None}


def live_state(state: dict[str, Any]) -> dict[str, Any]:
    """The STATE item as the page shows it: teams, clock, status and counters per side."""
    sides = {
        side: {
            counter[0].lower() + counter[1:]: state.get(f"{side}{counter}", 0)
            for counter in _STATE_COUNTERS
        }
        for side in ("home", "away")
    }
    for side in sides.values():
        side["xg"] = round(float(side["xg"]), 4)
    return {
        "matchId": state["matchId"],
        "homeTeam": state.get("homeTeam"),
        "awayTeam": state.get("awayTeam"),
        "status": state.get("status", "Scheduled"),
        "period": state.get("period"),
        "matchClock": state.get("matchClock"),
        "lastSeq": state.get("lastSeq", 0),
        "keyEvents": state.get("keyEvents", 0),
        "home": sides["home"],
        "away": sides["away"],
    }
