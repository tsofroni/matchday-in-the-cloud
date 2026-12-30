"""A plausible random match in the same envelope format as the converted StatsBomb data.

Teams and players are fictional. The match is built possession by possession: passes, receipts,
carries and pressure, ending in a lost ball, a foul, a clearance or a shot. Shot quality falls
with distance to goal, and a goal is drawn from that probability. The same seed always gives the
same match, so it can serve as a fallback and later as load-test input.
"""

from __future__ import annotations

import math
import random
import uuid
from dataclasses import dataclass, field

from generator.matchfile import Match
from services.common.envelope import Envelope
from services.common.score import final_score
from services.common.timeline import period_start_seconds

HOME = "Rheinufer SV"
AWAY = "FC Talbrücke"
SOURCE = "synthetic"

_FIRST = [
    "Ari",
    "Bel",
    "Cem",
    "Dan",
    "Eli",
    "Fin",
    "Gil",
    "Hal",
    "Ivo",
    "Jon",
    "Kai",
    "Lev",
    "Mats",
    "Nic",
    "Oli",
    "Pim",
    "Quin",
    "Ruben",
    "Sami",
    "Tor",
    "Udo",
    "Vik",
    "Wim",
    "Yan",
    "Zeno",
]
_LAST = [
    "Aschen",
    "Brenner",
    "Dahlberg",
    "Eckmann",
    "Falkner",
    "Grauwald",
    "Hollen",
    "Iversen",
    "Jarnik",
    "Kessel",
    "Lindqvist",
    "Morand",
    "Nowak",
    "Oberle",
    "Pfister",
    "Quast",
    "Rheder",
    "Stöhr",
    "Tamm",
    "Ullrich",
    "Voss",
    "Wendler",
    "Yilmaz",
    "Zorn",
]

GOAL = (120.0, 40.0)
SHOT_OUTCOMES_MISSED = ("Saved", "Off T", "Blocked", "Wayward", "Post")


@dataclass
class _Team:
    name: str
    formation: str
    on_pitch: list[str]
    bench: list[str]
    subs_left: int = field(default=5)


class _Builder:
    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.match_id = f"synthetic-{seed}"
        self.events: list[Envelope] = []
        names = self._names(32)
        self.teams = {
            HOME: _Team(HOME, "4231", names[0:11], names[11:16]),
            AWAY: _Team(AWAY, "433", names[16:27], names[27:32]),
        }

    def _names(self, count: int) -> list[str]:
        names: list[str] = []
        while len(names) < count:
            name = f"{self.rng.choice(_FIRST)} {self.rng.choice(_LAST)}"
            if name not in names:
                names.append(name)
        return names

    def emit(
        self,
        period: int,
        elapsed: float,
        type_: str,
        team: str,
        player: str | None = None,
        location: tuple[float, float] | None = None,
        **details: object,
    ) -> None:
        clock = period_start_seconds(period) + int(elapsed)
        self.events.append(
            Envelope(
                event_id=str(uuid.UUID(int=self.rng.getrandbits(128), version=4)),
                match_id=self.match_id,
                seq=len(self.events) + 1,
                match_clock=f"{clock // 60:02d}:{clock % 60:02d}",
                period=period,
                type=type_,
                team=team,
                player=player,
                location=[round(location[0], 1), round(location[1], 1)] if location else None,
                details={key: value for key, value in details.items() if value is not None},
            )
        )

    def opponent(self, team: str) -> str:
        return AWAY if team == HOME else HOME

    def player(self, team: str, exclude: str | None = None) -> str:
        choices = [name for name in self.teams[team].on_pitch if name != exclude]
        return self.rng.choice(choices)

    def build(self) -> Match:
        rng = self.rng
        for team in self.teams.values():
            self.emit(1, 0, "Starting XI", team.name, formation=team.formation)
        sub_minutes = {
            team: sorted(rng.uniform(55, 88) for _ in range(rng.randint(3, 5)))
            for team in self.teams
        }
        kick_off = rng.choice((HOME, AWAY))
        for period in (1, 2):
            length = 45 * 60 + rng.randint(60, 240 if period == 1 else 420)
            for team in (HOME, AWAY):
                self.emit(period, 0, "Half Start", team)
            in_possession = kick_off if period == 1 else self.opponent(kick_off)
            elapsed = 0.0
            while elapsed < length - 5:
                elapsed = self._substitutions(period, elapsed, sub_minutes)
                in_possession, elapsed = self._possession(period, elapsed, length, in_possession)
            for team in (HOME, AWAY):
                self.emit(period, length, "Half End", team)

        home_goals, away_goals = final_score(self.events, HOME, AWAY)
        header = {
            "matchId": self.match_id,
            "homeTeam": HOME,
            "awayTeam": AWAY,
            "homeScore": home_goals,
            "awayScore": away_goals,
            "matchDate": "2026-01-01",
            "source": SOURCE,
        }
        return Match(header=header, events=self.events)

    def _substitutions(self, period: int, elapsed: float, sub_minutes: dict) -> float:
        if period != 2:
            return elapsed
        minute = 45 + elapsed / 60
        for name, team in self.teams.items():
            while sub_minutes[name] and sub_minutes[name][0] <= minute and team.bench:
                sub_minutes[name].pop(0)
                off = self.rng.choice(team.on_pitch[1:])  # the goalkeeper stays
                on = team.bench.pop(0)
                team.on_pitch[team.on_pitch.index(off)] = on
                self.emit(period, elapsed, "Substitution", name, off, replacement=on)
        return elapsed

    def _possession(
        self, period: int, elapsed: float, length: float, team: str
    ) -> tuple[str, float]:
        """Play one possession; return the team that has the ball next and the new time."""
        rng = self.rng
        opponent = self.opponent(team)
        x, y = rng.uniform(20, 60), rng.uniform(5, 75)
        carrier = self.player(team)
        for _ in range(60):
            if elapsed >= length - 5:
                return team, elapsed
            # Pressure from the opponent on some touches.
            if rng.random() < 0.18:
                self.emit(
                    period, elapsed, "Pressure", opponent, self.player(opponent), (120 - x, 80 - y)
                )
            if rng.random() < 0.45:
                nx = min(118.0, x + rng.uniform(-2, 12))
                ny = min(79.0, max(1.0, y + rng.uniform(-10, 10)))
                self.emit(
                    period,
                    elapsed,
                    "Carry",
                    team,
                    carrier,
                    (x, y),
                    endLocation=[round(nx, 1), round(ny, 1)],
                )
                x, y = nx, ny
                elapsed += rng.uniform(0.8, 3)

            danger = max(0.0, (x - 85) / 35)
            roll = rng.random()
            if x > 88 and roll < 0.06 + 0.16 * danger:
                return self._shot(period, elapsed, team, carrier, x, y)
            if roll < 0.028:
                return self._foul(period, elapsed, team, carrier, x, y)
            if roll < 0.055:
                self.emit(
                    period,
                    elapsed,
                    "Duel",
                    opponent,
                    self.player(opponent),
                    (120 - x, 80 - y),
                    outcome="Won",
                )
                self.emit(
                    period,
                    elapsed + 1,
                    "Ball Recovery",
                    opponent,
                    self.player(opponent),
                    (120 - x, 80 - y),
                )
                return opponent, elapsed + rng.uniform(2, 5)

            target = self.player(team, exclude=carrier)
            nx = min(118.0, max(2.0, x + rng.uniform(-8, 22)))
            ny = min(79.0, max(1.0, y + rng.uniform(-20, 20)))
            complete = rng.random() < 0.80 - 0.25 * danger
            self.emit(
                period,
                elapsed,
                "Pass",
                team,
                carrier,
                (x, y),
                outcome="Complete" if complete else "Incomplete",
                recipient=target,
                endLocation=[round(nx, 1), round(ny, 1)],
            )
            elapsed += rng.uniform(1.2, 3.2)
            if not complete:
                if nx > 100 and rng.random() < 0.5:
                    self.emit(
                        period,
                        elapsed,
                        "Clearance",
                        opponent,
                        self.player(opponent),
                        (120 - nx, 80 - ny),
                    )
                self.emit(
                    period,
                    elapsed,
                    "Ball Recovery",
                    opponent,
                    self.player(opponent),
                    (120 - nx, 80 - ny),
                )
                return opponent, elapsed + rng.uniform(1, 4)
            self.emit(period, elapsed, "Ball Receipt*", team, target, (nx, ny))
            carrier, x, y = target, nx, ny
        return opponent, elapsed

    def _shot(
        self, period: int, elapsed: float, team: str, shooter: str, x: float, y: float
    ) -> tuple[str, float]:
        rng = self.rng
        distance = math.dist((x, y), GOAL)
        header = rng.random() < 0.15
        probability = 1 / (1 + math.exp(-(1.5 - 0.17 * distance - (0.8 if header else 0.0))))
        scored = rng.random() < probability
        outcome = "Goal" if scored else rng.choice(SHOT_OUTCOMES_MISSED)
        self.emit(
            period,
            elapsed,
            "Shot",
            team,
            shooter,
            (x, y),
            outcome=outcome,
            shotType="Open Play",
            bodyPart="Head" if header else rng.choice(("Right Foot", "Left Foot")),
            technique="Normal",
            endLocation=[120.0, round(rng.uniform(36, 44), 1)],
        )
        opponent = self.opponent(team)
        if scored:
            # Celebration and kick-off: the conceding team restarts.
            return opponent, elapsed + rng.uniform(45, 75)
        if outcome == "Saved":
            keeper = self.teams[opponent].on_pitch[0]
            self.emit(
                period,
                elapsed + 1,
                "Goal Keeper",
                opponent,
                keeper,
                (2.0, 40.0),
                goalKeeperType="Shot Saved",
            )
        return opponent, elapsed + rng.uniform(5, 20)

    def _foul(
        self, period: int, elapsed: float, team: str, fouled: str, x: float, y: float
    ) -> tuple[str, float]:
        rng = self.rng
        opponent = self.opponent(team)
        roll = rng.random()
        card = "Yellow Card" if roll < 0.15 else None  # no red cards: the line-up stays 11 v 11
        self.emit(
            period,
            elapsed,
            "Foul Committed",
            opponent,
            self.player(opponent),
            (120 - x, 80 - y),
            card=card,
        )
        self.emit(period, elapsed, "Foul Won", team, fouled, (x, y))
        return team, elapsed + rng.uniform(15, 40)


def synthetic_match(seed: int = 7) -> Match:
    return _Builder(seed).build()
