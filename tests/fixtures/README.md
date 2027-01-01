# Test fixtures

- `statsbomb_events_small.json`: 23 hand-written events in the StatsBomb open-data event format, with
  fictional teams and players. They cover each mapping the converter handles: Starting XI, both halves, a
  complete and an incomplete pass, a carry, a goal, a saved shot, a goalkeeper save, a card, a
  substitution and an own goal.
- `match_small.json`: Bayer Leverkusen 3-0 Bayern Munich (StatsBomb match 3895232, 10 Feb 2024), converted
  with `python -m generator convert --match 3895232 --key-events --out tests/fixtures/match_small.json`.
  It keeps only the key events (period markers, shots, cards, substitutions), 47 of the match's 4,159.

- `xg_known_shots.json`: 5 shots from matches the xG model never saw (Stanišić's and Frimpong's goals in
  3895232, a header, the longest shot of the held-out season and a penalty), with the probability
  scikit-learn gave each one. Written by `make train-xg`; `tests/services/test_xg.py` checks that the
  pure-Python scorer reproduces them.

Data source for `match_small.json` and `xg_known_shots.json`: [StatsBomb Open Data](https://github.com/statsbomb/open-data), used
under its licence with attribution. The full raw files stay in `data/`, which is git-ignored.
