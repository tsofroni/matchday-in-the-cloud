# Phase 1 post notes – "A football match is a data stream"

Raw material for the Phase 1 post. Numbers come from `python -m generator stats` and the timed replay.

## Story beats

1. **Hook:** 4,159 events in one Bundesliga match. Leverkusen 3-0 Bayern on 10 Feb 2024, the night the
   title race turned. That's about 43 events per minute, or one every 1.4 seconds.
2. **What is an event?** Show one envelope: Stanišić's goal at 17:35 (below). Who, what, where, when,
   and a few details. Everything downstream depends only on this format.
3. **Most of football is passing:** Pass 1,166, Ball Receipt 1,142, Carry 992, Pressure 400, and only
   23 shots. Goals are 3 events out of 4,159 (0.07%).
4. **From raw to envelope:** StatsBomb's raw event has freeze frames, line-ups and related event IDs.
   Keeping only what the pipeline needs shrinks 3.58 MB to 1.15 MB (32%), 277 bytes per event. That
   matters later: Kinesis bills per 25 KB payload unit and Lambda reads batches.
5. **Time is tricky:** StatsBomb's clock is cumulative, so first-half stoppage time (up to 46:58) overlaps
   the start of the second half (45:00). The replay runs each half from its own kick-off and skips the
   break: 97.7 minutes of play, 98 seconds at 60x.
6. **Trust, but verify:** the replay computes the score from events and prints it next to the official
   result. `FT Bayer Leverkusen 3-0 Bayern Munich (official 3-0)`. A converter bug would show as a
   mismatch.
7. **A synthetic match** with fictional teams (Rheinufer SV vs FC Talbrücke) uses the same format:
   ~3,400 events, ~28 shots, goals drawn from shot distance. Fallback, test input, and later load tests.
8. **Choices:** the standard library instead of statsbombpy/pandas (no dependency, nested data stays
   intact), `seq` = StatsBomb index, `emittedAt` only at emit time (ADR 0002).
9. **Next:** Phase 2 puts these envelopes on Kinesis, one match per partition key.

## One event (the first goal)

```json
{
  "eventId": "b1eb5bd8-29a5-4595-8851-7fab15cd4580",
  "matchId": "3895232",
  "seq": 924,
  "matchClock": "17:35",
  "period": 1,
  "type": "Shot",
  "team": "Bayer Leverkusen",
  "player": "Josip Stanišić",
  "location": [112.9, 49.7],
  "details": {
    "outcome": "Goal",
    "shotType": "Open Play",
    "bodyPart": "Right Foot",
    "technique": "Normal",
    "statsbombXg": 0.32476836,
    "endLocation": [120.0, 41.2, 1.7],
    "firstTime": true
  },
  "emittedAt": "2026-12-30T19:15:47.194Z"
}
```

StatsBomb gave this shot an xG of 0.32: such chances go in about one time in three.

## Numbers

| | Leverkusen 3-0 Bayern (3895232) | Bayern 2-2 Leverkusen (3895074) |
|---|---|---|
| Events | 4,159 | 4,346 |
| Playing time (break skipped) | 97.7 min | 100.4 min |
| Events per minute | 42.6 | 43.3 |
| Raw StatsBomb JSON | 3.58 MB | 3.75 MB |
| Converted envelopes | 1.15 MB (32%) | 1.21 MB (32%) |
| Average envelope | 277 bytes | 278 bytes |
| Replay at 60x (expected) | 98 s | 100 s |

Events by type (3895232): Pass 1,166 · Ball Receipt* 1,142 · Carry 992 · Pressure 400 ·
Ball Recovery 72 · Duel 59 · Block 31 · Dribble 30 · Interception 30 · Clearance 30 ·
Foul Committed 28 · Foul Won 27 · Miscontrol 26 · Goal Keeper 26 · Dispossessed 23 · Shot 23 ·
Dribbled Past 22 · Substitution 9 · Tactical Shift 5 · Half Start 4 · Half End 4 · Starting XI 2 ·
Injury Stoppage 2 · Referee Ball-Drop 2 · Player Off 1 · Player On 1 · Bad Behaviour 1 · Offside 1.

Goals: Stanišić 17:35, Grimaldo 49:03, Frimpong 94:38.

Synthetic matches (40 seeds): 3,179–3,690 events, 3,393 on average, 3.3 goals per match.

Tests: 99 passing after Phase 1 (24 after Phase 0).

- [x] Measured 60x replay: 98.5 s wall clock for 4,159 events (Python start-up included), FT 3-0 matches the official result
- [x] Replay detail around 22:00–24:17, the Leverkusen pressure spell before the break (Tella, Wirtz, Tah and Andrich shots in under two minutes): [whole_match(detail).png](<whole_match(detail).png>)
- [x] `python -m generator stats --match 3895232` output (prompt path blurred): [match_stats.png](match_stats.png)

## Screenshots

![Stats for Leverkusen 3-0 Bayern](match_stats.png)

![Replay detail, 22:00 to 24:17](<whole_match(detail).png>)

## Lessons learned

- **The plan said 3,400 events; the real match has 4,159.** Check numbers against the data before they
  go into a post. The synthetic generator is tuned to ~3,400, which is still plausible.
- **Windows consoles and player names:** printing "Stanišić" to a cp1252 console raises
  `UnicodeEncodeError`. The CLI switches stdout and stderr to UTF-8 at start-up.
- **Cumulative clocks:** sorting by `matchClock` alone would put first-half stoppage time after the
  start of the second half. Order by `seq` (StatsBomb's index), and time the replay per period.
- **Own goals come in pairs** (Own Goal Against and Own Goal For). Counting both would double the goal.
- The example `matchId` in the original plan (3895302) was wrong; Leverkusen 3-0 Bayern is 3895232.
