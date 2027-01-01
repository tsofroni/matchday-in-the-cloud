# Phase 4 post notes: "I built my own expected-goals model"

Raw material for the post. Nothing is published while building. Subtitle idea: "Here's how it
compares, and why the real one needs tracking data."

## Story beats

1. **What xG is, in one sentence.** The probability that a shot becomes a goal. Leverkusen beat Bayern
   3-0 from chances worth about one goal: xG is what turns "3-0" into a story.
2. **66,854 shots, 8 GB, 4 minutes.** Every men's match in the StatsBomb open data: 2,651 matches.
   Streamed, shots kept, raw files never stored (45 MB on disk). The converter from Phase 1 turned
   each shot into the same envelope the live stream carries.
3. **Seven features, one table.** Distance matters most, then "was it a header", then the angle. The
   lookup table for a central shot: 6 yards 0.59 (header 0.25), 12 yards 0.25, 18 yards 0.11,
   25 yards 0.04. Penalties get one number, 0.768: the conversion rate in the data.
4. **How I know it works.** The test set is chosen by match, never by shot, and the whole Leverkusen
   season is held out, so the replayed match was never seen in training.
   - Brier: mine 0.0802, StatsBomb 0.0750, constant guess 0.0955. Mine closes 75% of the gap.
   - Calibration: the curve follows the diagonal below 0.3 xG, where 94% of the shots are (the plot).
5. **The same number in a notebook and in Lambda.** One feature function, `services/common/xg.py`, is
   used by training and by the Lambda. The model is 1 KB of JSON, with no pickle, no numpy in Lambda
   and no endpoint. The unit tests check 5 known shots against scikit-learn to within 1e-9.
6. **Why not SageMaker?** A real-time endpoint bills every hour, even idle, for a model called about 25
   times per match. Serverless Inference adds a network hop and cold starts. Seven coefficients are a
   dot product (docs/exam-notes.md, Phase 4).
7. **Where it's wrong, and why.** The biggest disagreements with StatsBomb in the replayed season are
   goals they rate about twice as high or more (4 of the top 5), for example Grimaldo at Bochum in the 92nd minute: 0.32
   mine vs 0.86 theirs. Their model sees the goalkeeper and the defenders (freeze frames). The real
   Bundesliga match facts see all 22 players and the ball through optical tracking. That data isn't
   free, and it's the gap.
8. **Live.** The goal email now says how big the chance was, and `make state` shows xG next to the
   score while the match replays.

## Checklist

- [x] Measured: Brier and log loss, mine vs StatsBomb vs constant (`model/results/metrics.json`)
- [x] Plot: calibration (`model/results/calibration.png`)
- [x] Plot: mine vs StatsBomb per shot (`model/results/xg_vs_statsbomb.png`)
- [x] Measured: match xG for 3895232, mine vs StatsBomb
- [x] Measured: largest disagreements in the held-out season
- [x] Screenshot: `make state` with the xG line after a cloud replay: `make_state_xG.png`
- [x] Screenshot: the goal emails with xG (address hidden): `goal_emails_xG.png`
- [x] Screenshot: the STATE item in DynamoDB with `awayXg`: `dynamodb_state_item_xG.png`; one shot item
  with `xg`: `dynamodb_shot_item_xG.png`
- [ ] Optional, skipped: the notebook in the browser (the committed notebook shows the same tables)

## Results

Training run on 2027-01-01, seed 2024. Data: StatsBomb open data, 2,651 men's matches.

| Item | Value |
|---|---|
| Shots downloaded | 66,854 from 2,651 matches (8.07 GB streamed in 4.3 min; 45 MB kept) |
| Train / test | 52,435 shots from 2,094 matches / 14,143 shots from 557 matches (Leverkusen 2023/24 + 20% of the rest) |
| Brier, all test shots | mine 0.0802, StatsBomb 0.0750, constant 0.0955 |
| Log loss, all test shots | mine 0.2803, StatsBomb 0.2631, constant 0.3400 |
| Brier, Leverkusen 2023/24 (916 shots) | mine 0.0875, StatsBomb 0.0822, constant 0.1058 |
| Penalty xG | 0.768 |
| Strongest coefficients (standardised) | distance -0.99, header -0.53, angle +0.40 |
| 3895232 Leverkusen 3-0 Bayern | mine 1.01 - 0.87, StatsBomb 1.03 - 0.62 |
| Known shots (mine / StatsBomb) | Stanišić 17:35 goal 0.159 / 0.325; Frimpong 94:38 goal 0.003 / 0.009; header (Openda) 0.193 / 0.091; longest shot (Boniface, 62 yards) 0.0004 / 0.005; penalty (Salah, 2019 UCL final) 0.768 / 0.784 |
| Live `make state` after the cloud replay (10x, 2027-01-01) | Bayer Leverkusen 3-0 Bayern Munich, xG 1.01 - 0.87; shots 14 (9) - 9 (1); identical to the offline prediction |
| STATE item | `awayXg` 0.8747 (the sum of Bayern's 9 shots, stored as a DynamoDB number) |
| Shot item example | Amine Adli, 10:16, saved: `xg` 0.0549 (StatsBomb 0.068) |
| Goal emails | Stanišić 17:35 xG 0.16; Grimaldo 49:03 xG 0.11 (StatsBomb 0.16); Frimpong 94:38 xG 0.00 |
| Fingerprint | `462432b01bb8`. It differs from Phase 3's `cb6e889c67be` on purpose, because every shot item and the STATE item now carry xG |

Observations:

- The cloud matched the notebook to two decimals: the Lambda computes exactly what training
  predicted, because both run the same `services/common/xg.py`.
- Three goals worth 0.27 xG in total, from a team that created 1.01. The post's hook is in one line of
  `make state`.
