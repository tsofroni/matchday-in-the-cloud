"""Synthetic positional (tracking) data: 22 players and the ball, 25 frames a second.

Real Bundesliga tracking comes from optical cameras at 25 Hz. This is a stand-in for the load
test in Phase 6 (ADR 0007): plausible movement, not football. Players drift around the anchor
of a 4-4-2 with a damped random walk, both teams shift with the ball, and the ball travels from
player to player, sometimes in the air.

Each frame is one ordinary envelope with type "Tracking", so the stream, the processor and the
archive need no second format (ADR 0002 stays unchanged):
- location: the ball [x, y, z] on the 120 x 80 StatsBomb pitch, z in the same units,
- details:  {"frame": n, "home": [[shirt, x, y] x 11], "away": [...]},
- team:     the home team, because the envelope requires one.

The same seed always gives the same frames, so a test can pin them down.
"""

from __future__ import annotations

import math
import random
import uuid
from collections.abc import Iterator

from services.common.envelope import Envelope

TRACKING_TYPE = "Tracking"
FPS = 25
PITCH_LENGTH, PITCH_WIDTH = 120.0, 80.0
HALF_SECONDS = 45 * 60

# 4-4-2 for a team attacking towards x = 120, as (shirt, x, y).
_FORMATION = (
    (1, 6, 40),
    (2, 30, 70),
    (4, 28, 50),
    (5, 28, 30),
    (3, 30, 10),
    (7, 60, 72),
    (6, 55, 50),
    (8, 55, 30),
    (11, 60, 8),
    (9, 85, 46),
    (10, 82, 34),
)
_NAMESPACE = uuid.UUID("6f1d2c3e-58a4-4b5e-9d4c-2f7e0a1b9c8d")

BALL_SPEED = 18.0  # pitch units per second along the ground
PLAYER_NOISE = 0.9  # random acceleration, units per second squared
PLAYER_PULL = 0.6  # how strongly a player returns to his anchor
PLAYER_DAMPING = 0.9  # velocity kept per frame
TEAM_SHIFT = 0.35  # how far a team's block follows the ball along x


def _clamp(value: float, low: float, high: float) -> float:
    return low if value < low else high if value > high else value


def match_clock(frame: int) -> tuple[str, int]:
    """Clock "MM:SS" and period for a frame, with the second half starting at 45:00."""
    seconds = frame // FPS
    period = 1 if seconds < HALF_SECONDS else 2
    return f"{seconds // 60:02d}:{seconds % 60:02d}", period


class TrackingMatch:
    """One synthetic match. Call next_frame() 25 times for every second of play."""

    def __init__(
        self, match_id: str, *, home: str = "Home", away: str = "Away", seed: int = 0
    ) -> None:
        self.match_id = match_id
        self.home = home
        self.away = away
        self.frame = 0
        self._rng = random.Random(seed)
        self._anchors: list[tuple[int, float, float]] = []
        for shirt, x, y in _FORMATION:
            self._anchors.append((shirt, float(x), float(y)))
        for shirt, x, y in _FORMATION:  # the away team attacks towards x = 0
            self._anchors.append((shirt, PITCH_LENGTH - x, PITCH_WIDTH - y))
        self._pos = [[x, y] for _, x, y in self._anchors]
        self._vel = [[0.0, 0.0] for _ in self._anchors]
        self._carrier = 10  # home number 10 kicks off
        self._ball = [60.0, 40.0, 0.0]
        self._flight: tuple[list[float], int, float, float] | None = None
        self._elapsed = 0.0

    def _pick_target(self) -> int:
        home_side = self._carrier < 11
        keep = self._rng.random() < 0.8  # four passes in five reach a teammate
        team = range(0, 11) if home_side == keep else range(11, 22)
        choices = [index for index in team if index != self._carrier]
        return self._rng.choice(choices)

    def _move_ball(self, dt: float) -> None:
        if self._flight is None:
            target = self._pick_target()
            start = list(self._ball[:2])
            tx, ty = self._pos[target]
            distance = math.dist(start, (tx, ty))
            lofted = distance > 30 and self._rng.random() < 0.5
            duration = max(distance / BALL_SPEED, 0.2)
            self._flight = (start, target, duration, 0.0 if not lofted else distance * 0.25)
            self._elapsed = 0.0
        start, target, duration, peak = self._flight
        self._elapsed += dt
        share = min(self._elapsed / duration, 1.0)
        tx, ty = self._pos[target]
        self._ball[0] = start[0] + (tx - start[0]) * share
        self._ball[1] = start[1] + (ty - start[1]) * share
        self._ball[2] = 4 * peak * share * (1 - share)
        if share >= 1.0:
            self._carrier = target
            self._flight = None

    def _move_players(self, dt: float) -> None:
        shift = (self._ball[0] - PITCH_LENGTH / 2) * TEAM_SHIFT
        rand = self._rng.random
        kick = PLAYER_NOISE * 20  # uniform noise in [-kick/2, kick/2]: cheaper than gauss
        for index, (_, ax, ay) in enumerate(self._anchors):
            pos, vel = self._pos[index], self._vel[index]
            ax_now = ax + shift
            vel[0] = (
                vel[0] * PLAYER_DAMPING
                + ((ax_now - pos[0]) * PLAYER_PULL + (rand() - 0.5) * kick) * dt
            )
            vel[1] = (
                vel[1] * PLAYER_DAMPING + ((ay - pos[1]) * PLAYER_PULL + (rand() - 0.5) * kick) * dt
            )
            pos[0] = _clamp(pos[0] + vel[0] * dt, 0.0, PITCH_LENGTH)
            pos[1] = _clamp(pos[1] + vel[1] * dt, 0.0, PITCH_WIDTH)

    def next_frame(self) -> Envelope:
        dt = 1 / FPS
        self._move_players(dt)
        self._move_ball(dt)
        frame = self.frame
        self.frame += 1
        clock, period = match_clock(frame)
        players = [
            [shirt, round(x, 1), round(y, 1)]
            for (shirt, _, _), (x, y) in zip(self._anchors, self._pos, strict=True)
        ]
        return Envelope(
            event_id=str(uuid.uuid5(_NAMESPACE, f"{self.match_id}/{frame}")),
            match_id=self.match_id,
            seq=frame,
            match_clock=clock,
            period=period,
            type=TRACKING_TYPE,
            team=self.home,
            location=[round(v, 1) for v in self._ball],
            details={"frame": frame, "home": players[:11], "away": players[11:]},
        )

    def frames(self, seconds: float) -> Iterator[Envelope]:
        for _ in range(round(seconds * FPS)):
            yield self.next_frame()


def is_tracking(envelope: Envelope) -> bool:
    return envelope.type == TRACKING_TYPE
