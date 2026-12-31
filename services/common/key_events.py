"""Key events: the few events per match that change the score sheet or the match state.

About 150 of the roughly 4,000 events of a match are key events: line-ups, half start and end,
shots, own goals, substitutions and cards. The converter keeps only these for the small test
fixture (--key-events), and the processor writes only these to DynamoDB. Passes, carries and
the rest only move the match clock forward.
"""

from __future__ import annotations

from services.common.envelope import Envelope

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


def is_key_event(envelope: Envelope) -> bool:
    """True for the event types above and for any event that carries a card."""
    return envelope.type in KEY_EVENT_TYPES or "card" in envelope.details
