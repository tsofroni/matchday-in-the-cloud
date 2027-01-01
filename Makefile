# Matchday in the Cloud - developer commands.
# Run inside the activated virtualenv (.venv). Works with GNU make on Windows
# (cmd or sh) and on Linux CI: recipes avoid shell-specific syntax on purpose.

PYTHON ?= python
CDK_VERSION ?= 2.1151.0
CDK := npx --yes aws-cdk@$(CDK_VERSION)
CDK_CONTEXT = -c budgetEmail=$(BUDGET_EMAIL)

# Guard for every target that synthesizes the CDK app.
require-email = $(if $(BUDGET_EMAIL),,$(error BUDGET_EMAIL is not set. Example: make $@ BUDGET_EMAIL=you@example.com))

# Guard for every target that calls AWS: never fall back to the default profile (another account),
# and print the target account so it is visible before anything is created.
require-profile = $(if $(AWS_PROFILE),,$(error AWS_PROFILE is not set. In PowerShell: $$env:AWS_PROFILE = "matchday"))
show-account = @echo Target AWS account for profile $(AWS_PROFILE): && aws sts get-caller-identity --query Account --output text

.PHONY: help install lint format test synth diff bootstrap core-up matchday-up matchday-down replay \
	convert replay-local upload tail state reset-state poison dlq shots diagrams \
	shots-data train-xg notebook

help:
	@echo Targets: install lint format test synth diff bootstrap core-up matchday-up matchday-down replay
	@echo Local, no AWS: convert MATCH=3895232, replay-local MATCH=3895232 SPEED=60, MATCH=synthetic
	@echo Cloud, AWS_PROFILE: upload MATCH=3895232 - replay MATCH=3895232 SPEED=10 - tail MATCH=3895232
	@echo Phase 3, AWS_PROFILE: state MATCH=3895232 - reset-state - poison - dlq - shots
	@echo Phase 4, local, needs requirements-model.txt: shots-data - train-xg - notebook
	@echo Docs: diagrams renders docs/diagrams/*.png, needs requirements-docs.txt and Graphviz
	@echo CDK targets need BUDGET_EMAIL=you@example.com and, for AWS calls, AWS_PROFILE.

install:
	$(PYTHON) -m pip install --upgrade pip
	$(PYTHON) -m pip install -r requirements.txt -r requirements-dev.txt

lint:
	$(PYTHON) -m ruff check .
	$(PYTHON) -m ruff format --check .

format:
	$(PYTHON) -m ruff format .
	$(PYTHON) -m ruff check --fix .

test:
	$(PYTHON) -m pytest

synth:
	$(require-email)
	$(CDK) synth $(CDK_CONTEXT)

diff:
	$(require-email)
	$(require-profile)
	$(show-account)
	$(CDK) diff $(CDK_CONTEXT)

# Bootstraps the environment the app targets (account of the active credentials, eu-central-1).
# The CLI synthesizes the app first, so it needs the venv and BUDGET_EMAIL like the other targets.
bootstrap:
	$(require-email)
	$(require-profile)
	$(show-account)
	$(CDK) bootstrap $(CDK_CONTEXT)

core-up:
	$(require-email)
	$(require-profile)
	$(show-account)
	$(CDK) deploy CoreStack $(CDK_CONTEXT)

matchday-up:
	$(require-email)
	$(require-profile)
	$(show-account)
	$(CDK) deploy MatchdayStack $(CDK_CONTEXT)

matchday-down:
	$(require-email)
	$(require-profile)
	$(show-account)
	$(CDK) destroy MatchdayStack --force $(CDK_CONTEXT)

# Local generator (Phase 1, no AWS). MATCH=synthetic generates a random match instead.
MATCH ?= 3895232
SPEED ?= 60
CLOUD_SPEED = $(if $(filter command line,$(origin SPEED)),$(SPEED),10)
SEED ?= 7
REPLAY_SOURCE = $(if $(filter synthetic,$(MATCH)),--synthetic --seed $(SEED),--match $(MATCH))
MATCH_ID = $(if $(filter synthetic,$(MATCH)),synthetic-$(SEED),$(MATCH))

convert:
	$(PYTHON) -m generator convert --match $(MATCH)

replay-local:
	$(PYTHON) -m generator replay $(REPLAY_SOURCE) --speed $(SPEED)

# Cloud replay (Phase 2). upload needs CoreStack only (free); replay and tail also need the
# Kinesis stream from MatchdayStack (billed per hour). Cloud replays default to 10x.
upload:
	$(require-profile)
	$(show-account)
	$(PYTHON) -m generator upload $(REPLAY_SOURCE)

replay:
	$(require-profile)
	$(show-account)
	$(PYTHON) -m generator cloud-replay $(REPLAY_SOURCE) --speed $(CLOUD_SPEED)

tail:
	$(require-profile)
	$(PYTHON) -m generator tail --match $(MATCH_ID)

# Processing checks (Phase 3). state, reset-state, dlq and shots need CoreStack only;
# poison needs the stream (MatchdayStack).

state:
	$(require-profile)
	$(PYTHON) -m generator state --match $(MATCH_ID)

reset-state:
	$(require-profile)
	$(PYTHON) -m generator state --match $(MATCH_ID) --reset

poison:
	$(require-profile)
	$(PYTHON) -m generator poison --match $(MATCH_ID)

dlq:
	$(require-profile)
	$(PYTHON) -m generator dlq

shots:
	$(require-profile)
	$(PYTHON) -m generator shots

# Architecture diagrams (docs/architecture.md). Needs: pip install -r requirements-docs.txt and Graphviz.
diagrams:
	cd docs/diagrams && $(PYTHON) real_architecture.py && $(PYTHON) matchday_architecture.py

# xG model (Phase 4, ADR 0005). Local only, needs: pip install -r requirements-model.txt.
# shots-data streams about 8 GB of StatsBomb event files once and keeps only the shots (data/shots/).
shots-data:
	$(PYTHON) -m model.download_shots

# Writes services/common/xg_model.json, model/results/ and tests/fixtures/xg_known_shots.json.
train-xg:
	$(PYTHON) -m model.train_xg

# Re-runs the notebook in place, so its committed outputs match the current model.
notebook:
	$(PYTHON) -m jupyter nbconvert --to notebook --execute --inplace model/train_xg.ipynb
