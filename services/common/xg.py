"""Expected goals (xG): the probability that a shot becomes a goal.

Pure Python, no numpy: the processor Lambda scores shots with the coefficients in xg_model.json.
The training script (model/train_xg.py) uses shot_features() from here too, so the features a model
is trained on and the features it is served with can never drift apart. See
docs/adr/0005-xg-model.md for why these features and why penalties get a fixed value.

Coordinates are StatsBomb pitch units: 120 x 80, attacking towards x = 120, goal centre (120, 40),
posts at y = 36 and y = 44 (the goal is 8 units wide).
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

GOAL_X = 120.0
GOAL_Y = 40.0
HALF_GOAL_WIDTH = 4.0
SHOOTOUT_PERIOD = 5

FEATURES = (
    "distance",
    "angle",
    "header",
    "other_body_part",
    "free_kick",
    "first_time",
    "under_pressure",
)
DEFAULT_MODEL_PATH = Path(__file__).with_name("xg_model.json")


def distance_to_goal(x: float, y: float) -> float:
    return math.hypot(GOAL_X - x, GOAL_Y - y)


def goal_angle(x: float, y: float) -> float:
    """Angle in radians between the lines from the shot to the two posts."""
    dx = GOAL_X - x
    dy = y - GOAL_Y
    angle = math.atan2(2 * HALF_GOAL_WIDTH * dx, dx * dx + dy * dy - HALF_GOAL_WIDTH**2)
    return angle + math.pi if angle < 0 else angle


def is_scored_shot(shot: dict[str, Any]) -> bool:
    """Shots that get an xG: every shot in play, not the penalty shoot-out."""
    return shot.get("type") == "Shot" and shot.get("period") != SHOOTOUT_PERIOD


def is_penalty(shot: dict[str, Any]) -> bool:
    return (shot.get("details") or {}).get("shotType") == "Penalty"


def shot_features(shot: dict[str, Any]) -> dict[str, float] | None:
    """Model inputs of one non-penalty shot (envelope dict), or None if it cannot be scored."""
    if not is_scored_shot(shot) or is_penalty(shot):
        return None
    location = shot.get("location")
    if not location or len(location) < 2:
        return None
    x, y = float(location[0]), float(location[1])
    details = shot.get("details") or {}
    body_part = details.get("bodyPart")
    return {
        "distance": distance_to_goal(x, y),
        "angle": goal_angle(x, y),
        "header": float(body_part == "Head"),
        "other_body_part": float(body_part == "Other"),
        "free_kick": float(details.get("shotType") == "Free Kick"),
        "first_time": float(bool(details.get("firstTime"))),
        "under_pressure": float(bool(details.get("underPressure"))),
    }


@dataclass(frozen=True)
class XgModel:
    intercept: float
    coefficients: dict[str, float]
    means: dict[str, float]
    stds: dict[str, float]
    penalty_xg: float

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> XgModel:
        if tuple(data["features"]) != FEATURES:
            raise ValueError(f"model features {data['features']} do not match {FEATURES}")
        return cls(
            intercept=float(data["intercept"]),
            coefficients={f: float(data["coefficients"][f]) for f in FEATURES},
            means={f: float(data["means"][f]) for f in FEATURES},
            stds={f: float(data["stds"][f]) for f in FEATURES},
            penalty_xg=float(data["penaltyXg"]),
        )

    @classmethod
    def from_json(cls, path: Path = DEFAULT_MODEL_PATH) -> XgModel:
        return cls.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def probability(self, features: dict[str, float]) -> float:
        z = self.intercept + sum(
            self.coefficients[f] * (features[f] - self.means[f]) / self.stds[f] for f in FEATURES
        )
        return 1.0 / (1.0 + math.exp(-z))

    def xg(self, shot: dict[str, Any]) -> float | None:
        """xG of a shot envelope (dict), rounded to 4 decimals; None if it gets no xG."""
        if not is_scored_shot(shot):
            return None
        if is_penalty(shot):
            return round(self.penalty_xg, 4)
        features = shot_features(shot)
        if features is None:
            return None
        return round(self.probability(features), 4)


_default: XgModel | None = None


def load_default_model() -> XgModel:
    """The model shipped next to this file, read once per Lambda container."""
    global _default
    if _default is None:
        _default = XgModel.from_json()
    return _default
