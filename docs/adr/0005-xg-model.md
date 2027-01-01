# ADR 0005: The xG model

- **Status:** accepted
- **Date:** 2027-01-01
- **Phase:** 4
- **Builds on:** ADR 0004 (the processor enriches key events and updates the STATE item in one
  transaction)

## Context

Phase 4 adds the project's own match fact: expected goals (xG), the probability that a shot becomes a
goal. Every shot gets an xG value, and the match state keeps a running total per team. Phase 4 is done
when:

- the Brier score and a calibration plot are in the repo;
- unit tests cover 5 known shots;
- the live state shows xG next to the score.

What is available:

- **Training data.** StatsBomb open data has 2,651 men's matches with every shot's location, body part,
  shot type and outcome. It also has StatsBomb's own xG, which their model computes with the positions
  of the goalkeeper and the defenders at the moment of the shot (the "freeze frame").
- **The processor.** A Python Lambda with the Powertools layer and no other dependencies. Each shot is
  scored once, about 25 times per match.

## Decision

1. **A logistic regression on seven features.** It's explainable in one table, it trains in seconds,
   and it outputs a calibrated probability directly. The features:
   - `distance` to the goal centre;
   - `angle` between the lines to the two posts;
   - `header`, and `other_body_part` (anything that is neither foot nor head);
   - `free_kick`;
   - `first_time`;
   - `under_pressure`.

   All seven come from fields the converter already writes to the envelope, so the live stream carries
   everything the model needs. The features are standardised, so the size of a coefficient shows how
   much that feature matters.

2. **Penalties get a fixed value:** the conversion rate of the penalties in the training data, 0.768.
   Every penalty is taken from the same spot, so distance and angle say nothing. Adding a penalty flag to
   the regression would only learn that same rate with extra noise. Shots in the penalty shoot-out
   (period 5) get no xG, just as they don't count as shots in the match state.

3. **One feature function for training and serving.** `services/common/xg.py` is pure Python.
   `model/train_xg.py` calls its `shot_features()` to build the training matrix, and it computes the
   test scores with the same `XgModel` class the Lambda uses. Training and serving can't drift apart,
   and the unit tests check that the pure-Python scorer reproduces scikit-learn's probability for 5
   known shots to within 1e-9.

4. **The test set is chosen by match, with the replayed season held out.** Every Leverkusen 2023/24
   match goes into the test set, plus a seeded 20% of all other matches. The shots of one match never
   land on both sides, because shots from the same match share a team, a goalkeeper and a game state.
   The match the pipeline replays is therefore scored by a model that never saw it.

5. **Coefficients in a JSON file, not a pickle and not an endpoint.** `services/common/xg_model.json`
   holds the intercept, the coefficients, the feature means and standard deviations, and the penalty
   value: about 1 KB, readable, and diffable in a pull request. It sits in `services/` because the
   Lambda package contains only that folder.
   - **A pickle** would bring scikit-learn and numpy into Lambda (tens of MB) for one dot product. It
     would also tie the file to one library version, and unpickling runs code.
   - **A SageMaker real-time endpoint** bills for every hour its instance runs, idle or not, tens of
     dollars a month for a model that is called about 25 times per match. It breaks the project's rule
     that only the stream bills by the hour (ADR 0001, ADR 0003).
   - **SageMaker Serverless Inference** has no idle cost. It still adds a network call with cold starts
     to every shot, plus a container image to build and maintain.
   - **In Lambda,** scoring a shot is a few microseconds of arithmetic inside an invocation that runs
     anyway.

6. **Training runs offline, on a laptop.** `model/download_shots.py` streams each match's event file,
   keeps only the shots, and stores no raw files: about 8 GB in, about 45 MB kept, in the git-ignored
   `data/` folder. The training dependencies (numpy, scikit-learn, matplotlib, Jupyter) live in
   `requirements-model.txt`. They never reach Lambda or CI, and the CI tests of the training code skip
   themselves when scikit-learn is missing.

## Results

On 14,143 test shots from 557 matches (`model/results/metrics.json`):

| Model | Brier | Log loss |
|---|---|---|
| Mine | 0.0802 | 0.2803 |
| StatsBomb xG | 0.0750 | 0.2631 |
| Constant rate (10.9%) | 0.0955 | 0.3400 |

- Mine closes about 75% of the gap between a constant guess and StatsBomb's model.
- The calibration plot (`model/results/calibration.png`) tracks the diagonal closely below 0.3, where
  94% of the shots are. Above that there are few shots per bin, and the curve gets noisy.
- In the replayed match, Leverkusen 3-0 Bayern, mine gives 1.01 - 0.87 and StatsBomb 1.03 - 0.62.

## Consequences

- The enriched shot carries `xg`, and the STATE item gets `homeXg` and `awayXg`, added in the same
  transaction as the shot counters. A duplicate cancels the whole transaction, so replays don't double
  the xG (ADR 0004). The goal event and the goal email carry the xG of the goal.
- A new model is a new JSON file plus a CoreStack deploy, with no infrastructure change. `make
  train-xg` also rewrites the known-shot fixture, so the unit tests always match the shipped model.
- **Known limit:** the model can't see the goalkeeper or the defenders. A shot into an empty net and
  the same shot past a keeper on his line get the same value. Four of the five largest
  disagreements in the replayed season are goals that StatsBomb rates about twice as high or more: its
  freeze frame sees where the keeper and the defenders were, and mine can't. Closing that gap needs freeze-frame or tracking
  data. The official
  Bundesliga match facts use optical tracking of all players and the ball, which is not free.
- Possible improvements that keep the approach: non-linear distance terms, and freeze-frame features
  from StatsBomb's 360 data where it exists. Neither is needed for the demo.

Data: [StatsBomb Open Data](https://github.com/statsbomb/open-data).
