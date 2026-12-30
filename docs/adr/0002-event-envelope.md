# ADR 0002: The event envelope and the local generator

- **Status:** accepted
- **Date:** 2026-12-30
- **Phase:** 1

## Context

Every later phase consumes match events: the publisher puts them on Kinesis (Phase 2), the processor
builds match state and computes xG (Phases 3–4), and the fan page shows them (Phase 5). The source is
StatsBomb open data. A raw StatsBomb event has about 15 top-level keys plus a nested block per type
(freeze frames, tactics line-ups, related event IDs). One match is 4,159 events and 3.6 MB of JSON.
A synthetic generator must be able to stand in for real data, for testing and later for load tests.

## Decision

1. **One flat envelope** (`services/common/envelope.py`): `eventId, matchId, seq, matchClock, period,
   type, team, player, location, details, emittedAt`. It is a frozen dataclass, and its JSON
   (de)serialisation validates required keys, types, the `MM:SS` clock and the period range. Unknown
   fields are rejected, so a format change is always deliberate and comes with a test.
2. **Only what the pipeline needs.** `details` holds a few flat values per type: outcome, sub-type,
   shot body part, technique, StatsBomb xG and end location; pass recipient and height; card;
   replacement; formation. Freeze frames, line-ups, related events and numeric IDs are dropped. The
   converted match is 1.15 MB, 32% of the raw file, with 277 bytes per envelope on average.
3. **Raw JSON with the standard library instead of statsbombpy.** The open-data files are plain JSON on
   GitHub. `urllib` plus a cache in `data/raw/` (git-ignored) needs no pandas, keeps nested values
   intact (no NaN cleanup), and can run in a Lambda later without a layer.
4. **`seq` is StatsBomb's `index`,** the official event order. Events with the same clock second keep
   that order.
5. **`emittedAt` is set at emit time, never in the converted file.** The match clock says when something
   happened in the match; `emittedAt` says when the pipeline sent it. The difference is the end-to-end
   latency that Phase 5 measures.
6. **The replay skips half-time and keeps stoppage time.** StatsBomb's clock is cumulative (the second
   half starts at 45:00), so first-half stoppage time (up to 46:58) overlaps the start of the second
   half. `services/common/timeline.py` runs each period from its own start clock and stacks the periods:
   97.7 minutes of play, about 98 seconds at 60x.
7. **The score is computed from events** (`services/common/score.py`): a Shot with outcome Goal, or an
   Own Goal For event; shoot-out kicks are not counted. The replay prints the computed score next to the
   official result and exits with code 1 if they differ.

## Consequences

- Downstream code depends on one small module that the Lambdas can import without the generator.
- Adding a field means changing `envelope.py` and its tests on purpose; the validation enforces that.
- StatsBomb's own xG is kept per shot (`statsbombXg`), which is what Phase 4's model is checked against.
- The synthetic match uses fictional teams and players, so it can be shown and shared without licence
  questions.
