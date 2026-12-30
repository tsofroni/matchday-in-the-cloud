# Setup Guide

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

MatchdayStack holds the only resource billed per hour (the Kinesis stream, from Phase 2). Deploy it
only for a replay session, as described in [Phase 2](#phase-2--the-match-clock-in-the-cloud).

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
- **Remove everything** (end of the project). The match bucket must be empty before CoreStack can be
  deleted:

  ```powershell
  make matchday-down BUDGET_EMAIL=you@example.com
  $bucket = aws cloudformation describe-stacks --stack-name CoreStack --query "Stacks[0].Outputs[?OutputKey=='MatchBucketName'].OutputValue" --output text
  aws s3 rm "s3://$bucket" --recursive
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

## Phase 2 — The match clock in the cloud

Phase 2 replays a match into a Kinesis stream: a Step Functions workflow (the match clock) calls the
publisher Lambda once per match minute and waits `60 / speed` seconds in between. The work is split in
two parts so you can do the free part today and the billed part on another day.

### What gets billed, and what does not

| Resource | Stack | Billed when | Cost for this project |
|---|---|---|---|
| S3 bucket for match files | CoreStack | per GB stored and per request | ~1 MB per match: effectively $0 |
| Lambda `matchday-publisher` | CoreStack | only when invoked | 98 calls per replay, inside the always-free tier (1M requests a month): $0 |
| Step Functions `matchday-match-clock` (Standard) | CoreStack | per state transition, only while running | ~300 per replay; 4,000 a month are free (~13 replays), then $0.025 per 1,000 |
| CloudWatch log groups (7 days) and X-Ray traces | CoreStack | per GB of logs, per trace | a few KB per replay, inside the free tier: $0 |
| **Kinesis stream `matchday-events`** (1 shard, provisioned) | **MatchdayStack** | **every hour it exists, with or without traffic** | **$0.018 per hour ≈ $0.43 a day ≈ $13 a month if forgotten**, plus $0.0175 per million records (a match: $0.00007) |

Prices: AWS price list for eu-central-1, December 2026. Everything in CoreStack costs nothing while
nobody runs a replay, so it stays deployed. **The only thing that bills by the hour is the Kinesis
stream in MatchdayStack.** A one-hour session with one replay costs about $0.02.

| Part | What you do | Billed? | Time |
|---|---|---|---|
| **A** (today) | Update CoreStack (bucket, publisher, match clock), upload the match | No | ~20 min |
| **B** (another day) | Deploy MatchdayStack, replay at 10x, watch the stream, screenshots, **tear down** | Yes, ~$0.02 | ~45 min |

---

### Part A — Deploy the free part (CoreStack update, no hourly cost)

1. **Get the Phase 2 code.** After the Phase 2 pull request is merged:

   ```powershell
   git switch main
   git pull
   .venv\Scripts\Activate.ps1
   make install
   make test
   ```

   (To try it before merging: `git fetch` and `git switch phase-2-match-clock` instead.)

2. **Sign in and select the profile** (sessions expire after about 12 hours):

   ```powershell
   aws login --profile matchday
   $env:AWS_PROFILE = "matchday"
   ```

3. **Review the diff.** `make diff` shows both stacks; only CoreStack gets deployed in this part.

   ```powershell
   make diff BUDGET_EMAIL=you@example.com
   ```

   Expected for **CoreStack** (additions only, nothing deleted or replaced):

   - `AWS::S3::Bucket` (MatchBucket) and `AWS::S3::BucketPolicy` (deny non-TLS access)
   - `AWS::Lambda::Function` (Publisher), its `AWS::IAM::Role` and `AWS::IAM::Policy`:
     `s3:GetObject` on `matches/*` and `kinesis:PutRecords` on `stream/matchday-events` only, plus X-Ray
   - `AWS::StepFunctions::StateMachine` (MatchClock), its role and policy (`lambda:InvokeFunction` on
     the publisher, X-Ray, log delivery)
   - two `AWS::Logs::LogGroup` with 7-day retention
   - a code update of the watchdog Lambda (its package now contains the new `services/` files)

   Expected for **MatchdayStack**: a new `AWS::Kinesis::Stream`. **Do not deploy it today.**

4. **Deploy CoreStack only:**

   ```powershell
   make core-up BUDGET_EMAIL=you@example.com
   ```

   Answer `y` to the IAM question. New outputs: `MatchBucketName`, `PublisherFunctionName` and
   `MatchClockArn`.

5. **Check in the console** (region Frankfurt):
   - **Step Functions → State machines → `matchday-match-clock`**: the graph shows
     *Publish minute → Final whistle? → Wait one match minute*, looping back. 📸 Screenshot the graph.
   - **Lambda → `matchday-publisher`**: runtime Python 3.13, arm64, the Powertools layer attached.
   - **S3**: a bucket whose name starts with `corestack-matchbucket`, empty for now.
   - **Kinesis → Data streams**: **empty**. If a stream exists, something went wrong: run
     `make matchday-down BUDGET_EMAIL=you@example.com`.

6. **Upload the default match** (free; only needs CoreStack):

   ```powershell
   make upload MATCH=3895232
   ```

   Expected: `Uploaded 4159 events of Bayer Leverkusen vs Bayern Munich to s3://.../matches/3895232.json`.
   Optional: `make upload MATCH=3895074` for the 2-2 in Munich, `make upload MATCH=synthetic` for a
   synthetic match.

Part A is done. Nothing billed by the hour is running: you can stop here for today.

---

### Part B — Replay into Kinesis (billed, about 45 minutes, tear down at the end)

Plan one sitting for this part and **run the teardown (step 6) before you close the laptop**. The
stream bills from the moment step 2 finishes until step 6 finishes.

1. **Start of the session:**

   ```powershell
   git pull
   .venv\Scripts\Activate.ps1
   aws login --profile matchday
   $env:AWS_PROFILE = "matchday"
   ```

2. **Deploy the stream. ⏱ Billing starts here (~$0.018 per hour).**

   ```powershell
   make matchday-up BUDGET_EMAIL=you@example.com
   ```

   The diff before the prompt must show exactly one resource, `AWS::Kinesis::Stream`. It takes about a
   minute. Outputs: `StreamName = matchday-events` and `StreamArn`.

3. **Terminal 2: start the consumer first**, so it sees the match from kick-off:

   ```powershell
   .venv\Scripts\Activate.ps1
   $env:AWS_PROFILE = "matchday"
   make tail MATCH=3895232
   ```

   It prints `Tailing matchday-events (Ctrl+C to stop)...` and waits.

4. **Terminal 1: start the replay at 10x:**

   ```powershell
   make replay MATCH=3895232
   ```

   (`SPEED=10` is the default for cloud replays; `make replay MATCH=3895232 SPEED=60` takes about
   2 minutes.) It uploads the match again, checks that the stream is active, starts the match clock
   and prints the console link of the execution.

5. **Watch the match (about 10 minutes):**
   - Terminal 2 prints the events in bursts every 6 seconds, one burst per match minute, with the score
     on every goal. A few seconds after the final whistle it stops and prints a summary such as
     `Received 4159 events, in order, 0 duplicates, 0 unreadable. Score: Bayer Leverkusen 3, Bayern Munich 0.
     Put-to-stream lag: p50 ... ms`.
   - **Step Functions → `matchday-match-clock` → the running execution → Graph view**: the highlighted
     state moves between *Publish minute* and *Wait one match minute*.
     📸 **Screenshot the graph mid-match** (the Phase 2 post picture), plus the tail output.
   - When the execution shows **Succeeded**, open its **Output**: `publishedTotal` is `4159` and `done`
     is `true`. 📸 Screenshot it.
   - Optional: **Kinesis → `matchday-events` → Monitoring** shows *Incoming records*; **CloudWatch →
     Metrics → Matchday** shows `EventsPublished`.

   The "done when" check passes when the replay took about 10 minutes and the tail reports 4,159
   events in order. Save the numbers (duration, lag p50/p95) in `docs/posts/phase-2/notes.md`.

6. **Tear down. ⏱ Billing stops here.** Do this right after the replay, never "later":

   ```powershell
   make matchday-down BUDGET_EMAIL=you@example.com
   aws kinesis list-streams --region eu-central-1
   ```

   The list must be empty (`"StreamNames": []`). CoreStack stays deployed: it costs nothing while idle.

#### When to tear down

- **Always at the end of the session**, as soon as the replays and screenshots are done.
- **Before a break of more than an hour.** Deploying the stream again takes a minute.
- **If something goes wrong mid-replay**, stop the execution first (Step Functions console → the
  execution → **Stop execution**), then run `make matchday-down`. If you destroy the stream while a
  replay is running, the next publisher call fails and the execution stops by itself: nothing keeps
  billing.
- **Safety net:** the watchdog emails you if MatchdayStack is still up after 6 hours. Treat that email
  as "run `make matchday-down` now".

📸 Before closing: the tail summary and the graph screenshot go to `docs/posts/phase-2/`.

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
| `MissingDependencyException: ... pip install "botocore[crt]"` | boto3 needs the CRT extra to read `aws login` credentials: `git pull` and `make install` (requirements-dev.txt has `boto3[crt]`) |
| `Stream matchday-events not found: deploy it with make matchday-up` | MatchdayStack is not deployed (Part B, step 2) |
| `CoreStack has no output MatchBucketName` | CoreStack is from Phase 0: run Part A, step 4 (`make core-up`) |
| Execution fails in *Publish minute* with `NoSuchKey` | The match is not in the bucket: `make upload MATCH=<id>`, or use `make replay`, which uploads first |
| Execution fails with `ResourceNotFoundException` | The stream was deleted during the replay; deploy it again with `make matchday-up` |
| `make tail` shows nothing | It only shows new records: start it before `make replay`, or read the last 24 h with `python -m generator tail --match 3895232 --from-start` |
| `make tail` reports `OUT OF ORDER` | Records were retried after throttling (see ADR 0003); note the count for the post |
| No watchdog email | Subscription not confirmed (Step 6) or check the spam folder |
