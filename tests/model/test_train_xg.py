"""Training script: split by match, fit, export. Needs requirements-model.txt, so CI skips it."""

import math
import random

import pytest

pytest.importorskip("sklearn")

from model.train_xg import HELD_OUT, Shot, calibration_bins, fit, split_matches  # noqa: E402
from services.common.xg import XgModel  # noqa: E402


def synthetic_shots(matches: int = 60, per_match: int = 30, seed: int = 7) -> list[Shot]:
    """Shots whose goal chance falls with distance, a few penalties, a held-out season."""
    rng = random.Random(seed)
    shots = []
    for m in range(matches):
        competition, season = HELD_OUT if m < 5 else ("Test League", "2020/2021")
        for i in range(per_match):
            x, y = rng.uniform(85, 118), rng.uniform(20, 60)
            penalty = i == 0
            distance = math.hypot(120 - x, 40 - y)
            chance = 0.76 if penalty else 1 / (1 + math.exp(0.15 * distance - 0.5))
            shots.append(
                Shot(
                    envelope={
                        "matchId": f"m{m}",
                        "type": "Shot",
                        "period": 1,
                        "matchClock": "10:00",
                        "team": "A",
                        "location": [108.0, 40.0] if penalty else [x, y],
                        "details": {
                            "outcome": "Goal" if rng.random() < chance else "Saved",
                            "shotType": "Penalty" if penalty else "Open Play",
                            "bodyPart": rng.choice(["Right Foot", "Left Foot", "Head"]),
                            "statsbombXg": chance,
                        },
                    },
                    competition=competition,
                    season=season,
                    home_team="A",
                    away_team="B",
                )
            )
    return shots


def test_split_keeps_matches_whole_and_the_replayed_season_in_test():
    shots = synthetic_shots()
    train, test = split_matches(shots)
    assert not train & test
    assert train | test == {s.match_id for s in shots}
    assert {s.match_id for s in shots if s.held_out} <= test
    assert 0.2 < len(test) / len(train | test) < 0.35
    assert split_matches(shots) == (train, test)  # seeded: the same split every run


def test_fit_exports_a_model_lambda_can_load():
    model_dict, regression, means, stds = fit(synthetic_shots())
    model = XgModel.from_dict(model_dict)
    assert model_dict["coefficients"]["distance"] < 0  # further away, fewer goals
    assert 0.5 < model.penalty_xg < 1.0
    near = {"type": "Shot", "period": 1, "location": [112, 40], "details": {}}
    far = {**near, "location": [90, 40]}
    assert model.xg(near) > model.xg(far)


def test_calibration_bins_put_every_shot_in_exactly_one_bin():
    bins = calibration_bins([0.0, 0.05, 0.15, 0.99, 1.0], [0, 0, 1, 1, 1])
    assert sum(b["shots"] for b in bins) == 5
    assert bins[-1]["observed"] == 1.0
