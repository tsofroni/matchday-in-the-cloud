"""Train the xG logistic regression and export it as plain coefficients.

    python -m model.train_xg        # after python -m model.download_shots

Reads data/shots/matches/*.jsonl and writes:
- services/common/xg_model.json     the model the processor Lambda loads (no pickle)
- model/results/metrics.json        Brier score and log loss: mine vs StatsBomb xG vs a constant
- model/results/calibration.png     reliability curves, mine vs StatsBomb
- model/results/xg_vs_statsbomb.png per-shot comparison
- tests/fixtures/xg_known_shots.json  5 known shots with the probabilities scikit-learn gave them

The test set is chosen by match, never by shot: every Leverkusen 2023/24 match (the matches the
pipeline replays) plus a seeded 20% of all other matches. Shots of one match never end up on both
sides. Test scores are computed with services.common.xg.XgModel, the same code Lambda runs.

Data: StatsBomb open data, https://github.com/statsbomb/open-data
"""

from __future__ import annotations

import argparse
import json
import math
import random
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.linear_model import LogisticRegression

from model.download_shots import MATCHES_DIR
from services.common.xg import DEFAULT_MODEL_PATH, FEATURES, XgModel, is_penalty, shot_features

REPO_ROOT = Path(__file__).resolve().parent.parent
RESULTS_DIR = REPO_ROOT / "model" / "results"
KNOWN_SHOTS_PATH = REPO_ROOT / "tests" / "fixtures" / "xg_known_shots.json"
SEED = 2024
TEST_SHARE = 0.2
HELD_OUT = ("1. Bundesliga", "2023/2024")  # the season the pipeline replays
DEMO_MATCH_ID = "3895232"  # Bayer Leverkusen 3-0 Bayern Munich
SOURCE = "StatsBomb open data (https://github.com/statsbomb/open-data), men's competitions"


@dataclass(frozen=True)
class Shot:
    envelope: dict[str, Any]
    competition: str
    season: str
    home_team: str
    away_team: str

    @property
    def match_id(self) -> str:
        return self.envelope["matchId"]

    @property
    def details(self) -> dict[str, Any]:
        return self.envelope.get("details") or {}

    @property
    def goal(self) -> bool:
        return self.details.get("outcome") == "Goal"

    @property
    def statsbomb_xg(self) -> float | None:
        return self.details.get("statsbombXg")

    @property
    def held_out(self) -> bool:
        return (self.competition, self.season) == HELD_OUT


def load_shots(directory: Path = MATCHES_DIR) -> list[Shot]:
    shots = []
    for path in sorted(directory.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            shots.append(
                Shot(
                    envelope=record["envelope"],
                    competition=record["competition"],
                    season=record["season"],
                    home_team=record["homeTeam"],
                    away_team=record["awayTeam"],
                )
            )
    return shots


def split_matches(shots: list[Shot], seed: int = SEED) -> tuple[set[str], set[str]]:
    """(train match ids, test match ids): held-out season plus a seeded share of the rest."""
    held_out = {s.match_id for s in shots if s.held_out}
    others = sorted({s.match_id for s in shots} - held_out)
    rng = random.Random(seed)
    test = held_out | set(rng.sample(others, round(len(others) * TEST_SHARE)))
    return set(others) - test, test


def in_play(shots: list[Shot]) -> list[Shot]:
    """Shots that get an xG (no penalty shoot-out)."""
    return [s for s in shots if s.envelope.get("period") != 5]


def feature_matrix(shots: list[Shot]) -> tuple[np.ndarray, np.ndarray, list[Shot]]:
    rows, labels, kept = [], [], []
    for shot in shots:
        features = shot_features(shot.envelope)
        if features is None:
            continue
        rows.append([features[f] for f in FEATURES])
        labels.append(1 if shot.goal else 0)
        kept.append(shot)
    return np.array(rows, dtype=float), np.array(labels, dtype=int), kept


def fit(train: list[Shot]) -> tuple[dict[str, Any], LogisticRegression, np.ndarray, np.ndarray]:
    """Model dict (the JSON format), the fitted regression, and the feature means and stds."""
    x, y, _ = feature_matrix(train)
    means, stds = x.mean(axis=0), x.std(axis=0)
    stds[stds == 0] = 1.0
    regression = LogisticRegression(max_iter=1000)
    regression.fit((x - means) / stds, y)
    penalties = [s for s in in_play(train) if is_penalty(s.envelope)]
    penalty_xg = sum(s.goal for s in penalties) / len(penalties) if penalties else 0.76
    model = {
        "version": 1,
        "features": list(FEATURES),
        "intercept": float(regression.intercept_[0]),
        "coefficients": dict(zip(FEATURES, map(float, regression.coef_[0]), strict=True)),
        "means": dict(zip(FEATURES, map(float, means), strict=True)),
        "stds": dict(zip(FEATURES, map(float, stds), strict=True)),
        "penaltyXg": penalty_xg,
        "note": "Logistic regression on standardised features: (value - mean) / std.",
    }
    return model, regression, means, stds


def brier(p: list[float], y: list[int]) -> float:
    return sum((pi - yi) ** 2 for pi, yi in zip(p, y, strict=True)) / len(y)


def log_loss(p: list[float], y: list[int]) -> float:
    eps = 1e-15
    return -sum(
        yi * math.log(max(pi, eps)) + (1 - yi) * math.log(max(1 - pi, eps))
        for pi, yi in zip(p, y, strict=True)
    ) / len(y)


def scores(shots: list[Shot], model: XgModel, base_rate: float) -> dict[str, Any]:
    """Brier and log loss on shots that have both an xG of mine and a StatsBomb xG."""
    rows = [(model.xg(s.envelope), s.statsbomb_xg, int(s.goal)) for s in shots]
    rows = [r for r in rows if r[0] is not None and r[1] is not None]
    mine, theirs, y = ([r[i] for r in rows] for i in range(3))
    return {
        "shots": len(y),
        "goals": sum(y),
        "mine": {"brier": brier(mine, y), "logLoss": log_loss(mine, y), "xg": sum(mine)},
        "statsbomb": {"brier": brier(theirs, y), "logLoss": log_loss(theirs, y), "xg": sum(theirs)},
        "constant": {
            "brier": brier([base_rate] * len(y), y),
            "logLoss": log_loss([base_rate] * len(y), y),
        },
    }


def match_totals(shots: list[Shot], model: XgModel, match_id: str) -> dict[str, Any]:
    totals: dict[str, dict[str, float]] = {}
    for shot in in_play(shots):
        if shot.match_id != match_id:
            continue
        team = totals.setdefault(shot.envelope["team"], {"goals": 0, "mine": 0.0, "statsbomb": 0.0})
        team["goals"] += shot.goal
        team["mine"] += model.xg(shot.envelope) or 0.0
        team["statsbomb"] += shot.statsbomb_xg or 0.0
    return {t: {k: round(v, 2) for k, v in values.items()} for t, values in totals.items()}


def disagreements(shots: list[Shot], model: XgModel, top: int = 5) -> list[dict[str, Any]]:
    rows = []
    for shot in in_play(shots):
        mine, theirs = model.xg(shot.envelope), shot.statsbomb_xg
        if mine is None or theirs is None:
            continue
        rows.append(
            {
                "matchId": shot.match_id,
                "match": f"{shot.home_team} - {shot.away_team}",
                "matchClock": shot.envelope["matchClock"],
                "player": shot.envelope.get("player"),
                "outcome": shot.details.get("outcome"),
                "bodyPart": shot.details.get("bodyPart"),
                "mine": round(mine, 3),
                "statsbomb": round(theirs, 3),
            }
        )
    return sorted(rows, key=lambda r: abs(r["mine"] - r["statsbomb"]), reverse=True)[:top]


def known_shots(test: list[Shot], regression, means, stds, model_dict) -> list[dict[str, Any]]:
    """5 shots the unit tests must score exactly as scikit-learn did."""
    demo = [s for s in in_play(test) if s.match_id == DEMO_MATCH_ID]
    held = [s for s in in_play(test) if s.held_out and shot_features(s.envelope)]

    def first(candidates, label):
        for shot in candidates:
            return label, shot
        raise ValueError(f"no shot found for {label}")

    goals = [s for s in demo if s.goal and shot_features(s.envelope)]
    picks = [
        first([s for s in goals if s.envelope["matchClock"] == "17:35"], "Stanisic goal 17:35"),
        first([s for s in goals if s.envelope["matchClock"] == "94:38"], "Frimpong goal 94:38"),
        first([s for s in held if s.details.get("bodyPart") == "Head"], "header"),
        first(sorted(held, key=lambda s: -shot_features(s.envelope)["distance"]), "longest shot"),
        first([s for s in in_play(test) if is_penalty(s.envelope)], "penalty"),
    ]
    out = []
    for label, shot in picks:
        features = shot_features(shot.envelope)
        if features is None:
            expected = model_dict["penaltyXg"]
        else:
            row = (np.array([[features[f] for f in FEATURES]]) - means) / stds
            expected = float(regression.predict_proba(row)[0, 1])
        out.append(
            {
                "label": label,
                "envelope": shot.envelope,
                "expectedXg": expected,
                "statsbombXg": shot.statsbomb_xg,
            }
        )
    return out


def calibration_bins(p: list[float], y: list[int], bins: int = 10) -> list[dict[str, float]]:
    """Mean predicted vs observed goal rate per equal-width bin of predicted xG."""
    groups: dict[int, list[tuple[float, int]]] = {}
    for pi, yi in zip(p, y, strict=True):
        groups.setdefault(min(int(pi * bins), bins - 1), []).append((pi, yi))
    return [
        {
            "predicted": sum(m[0] for m in members) / len(members),
            "observed": sum(m[1] for m in members) / len(members),
            "shots": len(members),
        }
        for _, members in sorted(groups.items())
    ]


def plot_results(test: list[Shot], model: XgModel, metrics: dict, out_dir: Path) -> None:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    rows = [(model.xg(s.envelope), s.statsbomb_xg, int(s.goal)) for s in in_play(test)]
    rows = [r for r in rows if r[0] is not None and r[1] is not None]
    mine, theirs, y = ([r[i] for r in rows] for i in range(3))

    fig, (ax, hist) = plt.subplots(
        2, 1, figsize=(7, 8), gridspec_kw={"height_ratios": [3, 1]}, sharex=True
    )
    ax.plot([0, 1], [0, 1], color="#999999", linestyle="--", linewidth=1, label="perfect")
    for name, values, colour in (("My xG", mine, "#1f6feb"), ("StatsBomb xG", theirs, "#d9480f")):
        bins = calibration_bins(values, y)
        score = brier(values, y)
        ax.plot(
            [b["predicted"] for b in bins],
            [b["observed"] for b in bins],
            marker="o",
            color=colour,
            label=f"{name} (Brier {score:.4f})",
        )
    ax.set_ylabel("Share of shots that were goals")
    ax.set_title(f"Calibration on {len(y):,} test shots (matches not used for training)")
    ax.legend(loc="upper left")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    hist.hist([mine, theirs], bins=20, range=(0, 1), color=["#1f6feb", "#d9480f"], log=True)
    hist.set_xlabel("Predicted xG")
    hist.set_ylabel("Shots (log)")
    fig.text(0.99, 0.005, "Data: StatsBomb open data", ha="right", fontsize=8, color="#666666")
    fig.tight_layout()
    fig.savefig(out_dir / "calibration.png", dpi=120)
    plt.close(fig)

    fig, ax = plt.subplots(figsize=(6, 6))
    ax.scatter(theirs, mine, s=4, alpha=0.25, color="#1f6feb")
    ax.plot([0, 1], [0, 1], color="#999999", linestyle="--", linewidth=1)
    ax.set_xlabel("StatsBomb xG (uses goalkeeper and defender positions)")
    ax.set_ylabel("My xG (location, body part, shot type)")
    ax.set_title("Same shots, two models")
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    fig.text(0.99, 0.005, "Data: StatsBomb open data", ha="right", fontsize=8, color="#666666")
    fig.tight_layout()
    fig.savefig(out_dir / "xg_vs_statsbomb.png", dpi=120)
    plt.close(fig)


def train(
    shots: list[Shot], seed: int = SEED
) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]], list[Shot]]:
    """Returns (model JSON, metrics, known shots, test shots)."""
    train_ids, test_ids = split_matches(shots, seed)
    train_shots = [s for s in shots if s.match_id in train_ids]
    test_shots = [s for s in shots if s.match_id in test_ids]
    model_dict, regression, means, stds = fit(train_shots)
    train_in_play = in_play(train_shots)
    base_rate = sum(s.goal for s in train_in_play) / len(train_in_play)
    model_dict["trainedOn"] = {
        "source": SOURCE,
        "matches": len(train_ids),
        "shots": len(train_in_play),
        "trainedAt": datetime.now(UTC).strftime("%Y-%m-%d"),
    }
    model = XgModel.from_dict(model_dict)
    test_in_play = in_play(test_shots)
    non_penalty = [s for s in test_in_play if not is_penalty(s.envelope)]
    held = [s for s in test_in_play if s.held_out]
    metrics = {
        "split": {
            "trainMatches": len(train_ids),
            "testMatches": len(test_ids),
            "trainShots": len(train_in_play),
            "testShots": len(test_in_play),
            "seed": seed,
            "heldOut": f"{' '.join(HELD_OUT)} (all matches) + {TEST_SHARE:.0%} of the rest",
        },
        "baseRate": base_rate,
        "penaltyXg": model_dict["penaltyXg"],
        "test": scores(test_in_play, model, base_rate),
        "testNonPenalty": scores(non_penalty, model, base_rate),
        "leverkusen2023_24": scores(held, model, base_rate),
        "demoMatch": match_totals(test_shots, model, DEMO_MATCH_ID),
        "largestDisagreements": disagreements(held, model),
        "coefficients": model_dict["coefficients"],
    }
    checks = known_shots(test_shots, regression, means, stds, model_dict)
    return model_dict, metrics, checks, test_shots


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # newline="\n": the same bytes on Windows and Linux, so a retrain shows no false diff.
    path.write_text(
        json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shots", type=Path, default=MATCHES_DIR)
    args = parser.parse_args(argv)
    shots = load_shots(args.shots)
    if not shots:
        print(f"No shots in {args.shots}. Run: python -m model.download_shots")
        return 1
    model_dict, metrics, checks, test_shots = train(shots)
    write_json(DEFAULT_MODEL_PATH, model_dict)
    write_json(RESULTS_DIR / "metrics.json", metrics)
    write_json(KNOWN_SHOTS_PATH, checks)
    plot_results(test_shots, XgModel.from_dict(model_dict), metrics, RESULTS_DIR)

    split, test = metrics["split"], metrics["test"]
    print(
        f"Trained on {split['trainShots']:,} shots from {split['trainMatches']:,} matches; "
        f"tested on {split['testShots']:,} shots from {split['testMatches']:,} matches."
    )
    for name in ("mine", "statsbomb", "constant"):
        print(f"  {name:<10} Brier {test[name]['brier']:.4f}  log loss {test[name]['logLoss']:.4f}")
    print(f"Wrote {DEFAULT_MODEL_PATH.relative_to(REPO_ROOT)} and model/results/.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
