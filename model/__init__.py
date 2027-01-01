"""xG model: download the training shots, train the logistic regression, export its coefficients.

Training runs offline on a laptop (requirements-model.txt). Only the exported JSON and the
pure-Python scorer in services/common/xg.py reach Lambda (docs/adr/0005-xg-model.md).
"""
