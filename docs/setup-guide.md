# Setup Guide (Phase 0)

Step-by-step instructions to get Matchday in the Cloud running on your own AWS account.

Unlike a click-through console setup, every AWS resource here is created by **AWS CDK** from the code in
`infra/`. You run a few commands; the console is only used to check the result and for billing settings.

**Estimated time**: 45–60 minutes (plus waiting time for the budget test email)
**AWS Region**: `eu-central-1` (Frankfurt) – fixed in `infra/app.py`
**Shell**: PowerShell on Windows. Commands work the same in Git Bash unless noted.

What Phase 0 deploys (CoreStack, all near-zero cost, nothing billed per hour):

| Resource | Purpose | Cost |
|---|---|---|
| AWS Budgets budget `matchday-monthly` | Emails at $5 forecast and $15 actual spend (credits excluded) | Free (no budget actions) |
| SNS topic + email subscription | Delivers watchdog alerts | Free at this volume |
| Lambda `matchday-stack-watchdog` + hourly EventBridge rule | Emails you if MatchdayStack is left running > 6 h | Free tier (720 runs/month) |
| CloudWatch log group (7-day retention) | Watchdog logs | Cents at most |

MatchdayStack stays empty until Phase 2. Do not deploy it now.

---

## Prerequisites

- An AWS account where you can sign in as an administrator (not the root user).
- An email address for budget and watchdog alerts.

---

## Step 1 — Install the tools

Run in PowerShell (skip anything already installed):

```powershell
winget install --id Python.Python.3.13 -e
winget install --id OpenJS.NodeJS.LTS -e
winget install --id ezwinports.make -e
winget install --id Git.Git -e
winget install --id Amazon.AWSCLI -e
winget install --id GitHub.cli -e
```

**Close and reopen your terminal** so the new `PATH` is picked up, then check:

```powershell
py -3.13 --version     # Python 3.13.x
node --version         # v22 or newer
make --version         # GNU Make 4.x
aws --version          # aws-cli/2.x
```

The CDK CLI is not installed globally; the Makefile runs a pinned version through `npx`.

---

## Step 2 — Set up AWS access for the CLI

Use a named profile called `matchday` so this project never uses the wrong account by accident.

### Option A (simplest): sign in with your console credentials

```powershell
aws login --profile matchday --region eu-central-1
```

A browser window opens; sign in with your IAM (admin) user. The session lasts up to 12 hours; run the
command again when it expires.

### Option B: IAM Identity Center (SSO)

If you already use IAM Identity Center:

```powershell
aws configure sso --profile matchday
```

Choose your account, the `AdministratorAccess` permission set and region `eu-central-1`.
Later sessions: `aws sso login --profile matchday`.

### Use the profile in this terminal

```powershell
$env:AWS_PROFILE = "matchday"
$env:AWS_REGION  = "eu-central-1"
aws sts get-caller-identity
```

Check that the `Account` shown is the account you want to use. That is the account every following step deploys to. Don't write the
12-digit number into any file in the repository.

---

## Step 3 — Get the code and run it locally

```powershell
cd C:\Users\<you>\OneDrive\Projects\Serverless
git clone https://github.com/tsofroni/matchday-in-the-cloud.git   # skip if the folder exists
cd matchday-in-the-cloud

py -3.13 -m venv .venv
.venv\Scripts\Activate.ps1
make install
make lint
make test
make synth BUDGET_EMAIL=you@example.com
```

If `Activate.ps1` is blocked, run once: `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`.

Expected: lint passes, all tests pass, and synth ends with `Successfully synthesized to ...\cdk.out`.
`BUDGET_EMAIL` is passed to CDK as context (`-c budgetEmail=...`); it is never stored in the repo.

---

## Step 4 — Bootstrap CDK in eu-central-1 (once per account and region)

Keep the virtual environment from Step 3 **active** for this and every following step: every CDK
command (bootstrap included) first runs `python infra/app.py`, which needs `aws-cdk-lib` from `.venv`
and the `budgetEmail` context.

The `$env:` variables from Step 2 only live in the terminal where you set them. In every new terminal,
set them again before any command that talks to AWS. Otherwise the CLI silently falls back to the
`default` profile, which may be a different account.

```powershell
$env:AWS_PROFILE = "matchday"; $env:AWS_REGION = "eu-central-1"
make bootstrap BUDGET_EMAIL=you@example.com
```

CDK bootstraps the environment the app targets: the account of your active `matchday` profile in
`eu-central-1`, so you don't have to type the account ID. The make targets that call AWS (`bootstrap`,
`diff`, `core-up`, `matchday-up`, `matchday-down`) stop if `AWS_PROFILE` is not set. Before they run,
they print the target account: check that it is the one from Step 2.

This creates the `CDKToolkit` CloudFormation stack: an S3 bucket for Lambda code assets, an ECR
repository (unused here) and the IAM roles CDK deploys with. Cost: a few cents a month at most.

Check: **CloudFormation → Stacks** in `eu-central-1` shows `CDKToolkit` with status `CREATE_COMPLETE`.

---

## Step 5 — Review the diff, then deploy CoreStack

Always read the diff before a deploy: this is the step that can cost money.

```powershell
make diff BUDGET_EMAIL=you@example.com
```

Expected for CoreStack (new resources only, no deletions):

- `AWS::Budgets::Budget` (MonthlyBudget)
- `AWS::SNS::Topic` and `AWS::SNS::Subscription` (email)
- `AWS::Logs::LogGroup` (7-day retention)
- `AWS::IAM::Role` and `AWS::IAM::Policy` (DescribeStacks on MatchdayStack only, sns:Publish on the topic, X-Ray)
- `AWS::Lambda::Function`, `AWS::Lambda::Permission`
- `AWS::Events::Rule` (rate 1 hour)

Nothing of type Kinesis, NAT gateway, VPC or SageMaker. Then deploy:

```powershell
make core-up BUDGET_EMAIL=you@example.com
```

CDK shows the IAM changes and asks `Do you wish to deploy these changes (y/n)?` – answer `y`.
At the end it prints the outputs `AlertsTopicArn` and `StackWatchdogFunctionName`.

📸 Save a screenshot of the diff and the deploy output to `docs/posts/phase-0/` for the post.

---

## Step 6 — Confirm the alert subscription

You receive an email **"AWS Notification - Subscription Confirmation"**. Click **Confirm subscription**.
Without this, watchdog alerts are not delivered (budget emails do not need it; they go out directly).

Check: **SNS → Topics → CoreStack-AlertsTopic… → Subscriptions** shows status `Confirmed`.

---

## Step 7 — Check the resources in the console

1. **Billing and Cost Management → Budgets**: `matchday-monthly`, $15 monthly, two alerts
   ($5 forecasted, $15 actual). Under budget settings, "Credits" and "Refunds" are excluded.
2. **Lambda → Functions → matchday-stack-watchdog**: runtime Python 3.13, arm64, the Powertools layer
   attached, tag `project = matchday`.
3. **EventBridge → Rules**: `CoreStack-StackWatchdogSchedule…`, schedule `rate(1 hour)`, enabled.
4. **CloudWatch → Log groups → /aws/lambda/matchday-stack-watchdog**: retention 1 week. After the first
   hourly run you see a log line `Watched stack not deployed`.

---

## Step 8 — Test the alert emails

### 8a. Watchdog alert (instant)

```powershell
'{"test": true}' | Out-File -Encoding ascii payload.json
aws lambda invoke --function-name matchday-stack-watchdog --payload fileb://payload.json out.json
Get-Content out.json      # {"status": "test-alert-sent"}
Remove-Item payload.json, out.json
```

Within a minute you get **"Matchday watchdog: test alert"**.

### 8b. Budget alert (the Phase 0 "done when" check)

AWS Budgets has no "send test" button, so lower the forecast threshold for a moment:

```powershell
npx --yes aws-cdk@2.1151.0 deploy CoreStack -c budgetEmail=you@example.com -c budgetForecastUsd=0.01
```

Budgets evaluates spend up to three times a day, so the email **"AWS Budgets: matchday-monthly has
exceeded your alert threshold"** can take several hours. It only fires if the account has some real
(non-credit) spend this month; if your spend is exactly $0.00, the watchdog test in 8a proves the email
path and the budget will alert as soon as there is spend.

When the email has arrived, restore the normal threshold:

```powershell
make core-up BUDGET_EMAIL=you@example.com
```

📸 Screenshot the budget email (hide your address) for `docs/posts/phase-0/`.

---

## Step 9 — Activate the cost allocation tag

Every resource carries the tag `project=matchday`, but Cost Explorer only groups by it once activated.

1. **Billing and Cost Management → Cost allocation tags → User-defined cost allocation tags**.
2. Select `project` → **Activate**.

The tag appears up to 24 hours after the first deploy; come back later if it is not listed yet.
Phase 6 uses this tag to report what one replayed match costs.

---

## Step 10 — Publish the repository and check CI

```powershell
gh auth login                                  # once
gh repo create tsofroni/matchday-in-the-cloud --public --source . --push
gh run watch                                   # follow the CI run
```

CI (`.github/workflows/ci.yml`) runs lint, tests and `cdk synth` on every pull request and every push to
`main`. It needs no AWS credentials. From Phase 1 on, work on a branch and open one pull request per
milestone.

📸 Screenshot the green CI run.

---

## Step 11 — Daily habits and teardown

- **After every session from Phase 2 on:** `make matchday-down BUDGET_EMAIL=you@example.com`.
  The watchdog emails you if MatchdayStack is still up after 6 hours.
- **Check the stacks:** `aws cloudformation list-stacks --stack-status-filter CREATE_COMPLETE UPDATE_COMPLETE`.
- **Remove everything** (end of the project):

  ```powershell
  make matchday-down BUDGET_EMAIL=you@example.com
  npx --yes aws-cdk@2.1151.0 destroy CoreStack -c budgetEmail=you@example.com
  ```

  Then delete the `CDKToolkit` stack in CloudFormation (empty its S3 bucket first) if no other CDK
  project uses this account and region.

---

## Phase 1 — Replay a match locally (no AWS, about 5 minutes)

Phase 1 runs entirely on your machine: nothing is deployed and nothing costs money. Keep the venv
active (`.venv\Scripts\Activate.ps1`); no AWS profile or `BUDGET_EMAIL` is needed.

1. **Pull the latest code and reinstall** (no new dependencies, but it does no harm):

   ```powershell
   git pull
   make install
   make test
   ```

2. **List the matches:** `python -m generator matches`. The first run downloads the season file from
   StatsBomb open data into `data/raw/` (git-ignored).
3. **Replay the default match at 60x:** `python -m generator replay --match 3895232 --speed 60`
   (or `make replay-local`). It takes about 98 seconds and ends with
   `FT  Bayer Leverkusen 3-0 Bayern Munich (official 3-0)`. Press Ctrl+C to stop early.
4. **Try the variants:**
   - Only the big moments: `python -m generator replay --speed 0 --only Shot,Substitution`
   - The 2-2 in Munich: `python -m generator replay --match 3895074 --speed 0 --only Shot`
   - A synthetic match: `python -m generator replay --synthetic --seed 7 --speed 0 --only Shot`
   - Raw envelopes: `python -m generator replay --speed 0 --jsonl --only Shot | Select-Object -First 1`
5. **Numbers for the post:** `python -m generator stats --match 3895232`.

📸 Screenshot (or screen-record) the 60x replay and the `stats` output for the Phase 1 post.

---

## Troubleshooting

| Problem | Fix |
|---|---|
| `BUDGET_EMAIL is not set` | Add `BUDGET_EMAIL=you@example.com` to the make command |
| `make: command not found` | Reopen the terminal after installing make (PATH update) |
| `Unable to resolve AWS account` / expired token | `aws login --profile matchday` (or `aws sso login`) and set `$env:AWS_PROFILE` |
| `ModuleNotFoundError: No module named 'aws_cdk'` | The venv is not active: `.venv\Scripts\Activate.ps1` (CDK runs `python infra/app.py` for every command) |
| `Missing CDK context 'budgetEmail'` | Use the make targets, or add `-c budgetEmail=you@example.com` to raw `npx aws-cdk` commands |
| `SSM parameter /cdk-bootstrap/... not found` | Step 4 (bootstrap) was skipped or ran in another region |
| Deploy fails on the Powertools layer parameter | Check the region is `eu-central-1`; the public parameter `/aws/service/powertools/python/arm64/python3.13/latest` must resolve |
| `UnicodeEncodeError` printing player names | Use `python -m generator` (it switches the console to UTF-8); for your own scripts set `$env:PYTHONIOENCODING = "utf-8"` |
| `urlopen error` on the first replay | No internet access to raw.githubusercontent.com; the download is cached in `data/raw/` after one success |
| No watchdog email | Subscription not confirmed (Step 6) or check the spam folder |
