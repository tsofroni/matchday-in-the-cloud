"""Enrichment: what the processor adds to an envelope before it stores or announces it.

Pure functions, no AWS. The envelope stays unchanged; the enriched event is a plain dict with the
envelope's camelCase fields plus:
- side / opponent: "home" or "away" and the other team, from the match header,
- isGoal / scoringSide: via services.common.score.goal_for (an own goal counts for the other side),
- onTarget: for shots, whether the keeper had to deal with it,
- xg: for shots, expected goals from services.common.xg (None in the penalty shoot-out),
- processedAt / lagMs: when the processor saw the event, and how long after it was emitted.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from services.common.envelope import Envelope
from services.common.score import goal_for
from services.common.xg import XgModel

ON_TARGET_OUTCOMES = frozenset({"Goal", "Saved", "Saved to Post"})


class UnknownTeamError(ValueError):
    """The event's team is neither the home nor the away team of its match."""


def utc_now() -> datetime:
    return datetime.now(UTC)


def iso(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def side_of(team: str, header: dict[str, Any]) -> str:
    if team == header["homeTeam"]:
        return "home"
    if team == header["awayTeam"]:
        return "away"
    raise UnknownTeamError(f"team {team!r} does not play in match {header.get('matchId')}")


def lag_ms(emitted_at: str | None, processed: datetime) -> float | None:
    """Milliseconds from emittedAt (set by the publisher) to now; None if never emitted."""
    if not emitted_at:
        return None
    emitted = datetime.fromisoformat(emitted_at.replace("Z", "+00:00"))
    return round((processed - emitted).total_seconds() * 1000, 1)


def enrich(
    envelope: Envelope,
    header: dict[str, Any],
    processed: datetime,
    xg_model: XgModel | None = None,
) -> dict[str, Any]:
    side = side_of(envelope.team, header)
    scorer = goal_for(envelope)
    enriched = envelope.to_dict()
    enriched.update(
        {
            "side": side,
            "opponent": header["awayTeam"] if side == "home" else header["homeTeam"],
            "isGoal": scorer is not None,
            "scoringSide": side_of(scorer, header) if scorer is not None else None,
            "processedAt": iso(processed),
            "lagMs": lag_ms(envelope.emitted_at, processed),
        }
    )
    if envelope.type == "Shot":
        enriched["onTarget"] = envelope.details.get("outcome") in ON_TARGET_OUTCOMES
        if xg_model is not None:
            enriched["xg"] = xg_model.xg(enriched)
    return enriched
