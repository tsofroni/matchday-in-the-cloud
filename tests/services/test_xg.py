"""The xG scorer Lambda runs: pure Python, reproducing scikit-learn on 5 known shots."""

import json
import math
from pathlib import Path

import pytest

from services.common.xg import (
    DEFAULT_MODEL_PATH,
    FEATURES,
    XgModel,
    distance_to_goal,
    goal_angle,
    load_default_model,
    shot_features,
)

KNOWN_SHOTS = Path(__file__).resolve().parents[1] / "fixtures" / "xg_known_shots.json"


def shot(x, y, **details):
    return {
        "type": "Shot",
        "period": 1,
        "location": [x, y],
        "details": {"shotType": "Open Play", "bodyPart": "Right Foot", **details},
    }


@pytest.fixture(scope="module")
def model():
    return load_default_model()


@pytest.mark.parametrize(
    "known", json.loads(KNOWN_SHOTS.read_text(encoding="utf-8")), ids=lambda k: k["label"]
)
def test_known_shots_score_exactly_as_scikit_learn_did(model, known):
    features = shot_features(known["envelope"])
    if features is not None:  # the penalty has no features, only the fixed rate
        assert model.probability(features) == pytest.approx(known["expectedXg"], abs=1e-9)
    mine = model.xg(known["envelope"])
    assert mine == pytest.approx(known["expectedXg"], abs=5e-5)  # rounded to 4 decimals
    # Not StatsBomb's value (they use player positions), but in the same region.
    assert abs(mine - known["statsbombXg"]) < 0.25


def test_five_known_shots_cover_goals_a_header_a_long_shot_and_a_penalty():
    labels = [k["label"] for k in json.loads(KNOWN_SHOTS.read_text(encoding="utf-8"))]
    assert len(labels) == 5
    assert {"header", "longest shot", "penalty"} <= set(labels)


def test_geometry_in_statsbomb_units():
    assert distance_to_goal(108, 40) == pytest.approx(12.0)  # the penalty spot
    assert goal_angle(108, 40) == pytest.approx(2 * math.atan(4 / 12))
    assert goal_angle(108, 40) > goal_angle(108, 20)  # central beats wide
    assert goal_angle(120, 40) == pytest.approx(math.pi)  # on the goal line, between the posts


def test_closer_and_more_central_shots_are_worth_more(model):
    assert model.xg(shot(110, 40)) > model.xg(shot(100, 40)) > model.xg(shot(85, 40))
    assert model.xg(shot(108, 40)) > model.xg(shot(108, 20))


def test_a_header_is_worth_less_than_a_foot_shot_from_the_same_spot(model):
    assert model.xg(shot(110, 40, bodyPart="Head")) < model.xg(shot(110, 40))


def test_a_penalty_gets_the_fixed_conversion_rate(model):
    penalty = shot(108, 40, shotType="Penalty")
    assert shot_features(penalty) is None
    assert model.xg(penalty) == round(model.penalty_xg, 4)
    assert 0.7 < model.penalty_xg < 0.85


def test_no_xg_for_other_events_the_shootout_or_shots_without_a_location(model):
    assert model.xg({"type": "Pass", "period": 1, "location": [100, 40]}) is None
    assert model.xg({**shot(108, 40, shotType="Penalty"), "period": 5}) is None
    assert model.xg({**shot(110, 40), "location": None}) is None


def test_features_are_the_ones_the_model_was_trained_on():
    features = shot_features(shot(110, 40, firstTime=True, underPressure=True))
    assert tuple(features) == FEATURES
    assert features["first_time"] == features["under_pressure"] == 1.0


def test_shipped_model_file_is_plain_json_with_every_feature():
    data = json.loads(DEFAULT_MODEL_PATH.read_text(encoding="utf-8"))
    assert data["features"] == list(FEATURES)
    for key in ("coefficients", "means", "stds"):
        assert set(data[key]) == set(FEATURES)
    assert all(data["stds"][f] > 0 for f in FEATURES)
    assert data["trainedOn"]["shots"] > 10_000
    assert "StatsBomb" in data["trainedOn"]["source"]


def test_a_model_with_other_features_is_rejected():
    data = json.loads(DEFAULT_MODEL_PATH.read_text(encoding="utf-8"))
    data["features"] = data["features"][:-1]
    with pytest.raises(ValueError, match="do not match"):
        XgModel.from_dict(data)
