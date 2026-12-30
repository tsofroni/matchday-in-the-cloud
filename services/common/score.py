"""Who scored: the score is computed from events, never copied from the result.

A goal is either a Shot with outcome "Goal" or an "Own Goal For" event. StatsBomb records an own
goal twice: "Own Goal Against" for the team that put the ball into its own net and "Own Goal For"
for the team that gets the goal, so counting only "Own Goal For" credits the right team.
Penalty shoot-out kicks (period 5) decide a winner but are not goals.
"""

from __future__ import annotations

from collections.abc import Iterable

from services.common.envelope import Envelope

SHOOTOUT_PERIOD = 5


def goal_for(envelope: Envelope) -> str | None:
    """The team credited with a goal by this event, or None."""
    if envelope.period == SHOOTOUT_PERIOD:
        return None
    if envelope.type == "Shot" and envelope.details.get("outcome") == "Goal":
        return envelope.team
    if envelope.type == "Own Goal For":
        return envelope.team
    return None


def final_score(envelopes: Iterable[Envelope], home: str, away: str) -> tuple[int, int]:
    """(home goals, away goals) after all given events."""
    goals = {home: 0, away: 0}
    for envelope in envelopes:
        team = goal_for(envelope)
        if team is not None:
            if team not in goals:
                raise ValueError(f"goal for unknown team {team!r}")
            goals[team] += 1
    return goals[home], goals[away]
