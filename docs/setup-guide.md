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

MatchdayStack holds the only resource billed per hour (the Kinesis stream, from Phase 2) and, from
Phase 3, the two consumers bound to it. Deploy it only for a replay session, as described in
[Phase 2](#phase-2--the-match-clock-in-the-cloud) and
[Phase 3](#phase-3--processing-match-state-and-the-archive).
[Phase 4](#phase-4--my-own-xg-model) adds xG to the processor and nothing new that bills.
[Phase 5](#phase-5--the-live-fan-page) adds the public fan page: a third stack, FanStack, on CloudFront's
flat-rate Free plan ($0), and nothing new that bills per hour.
[Phase 6](#phase-6--limits-costs-and-lessons) adds the load test and goal commentary to CoreStack (free
while idle) and a fourth stack, LoadTestStack, with a small Fargate task billed per hour: deploy it only
for the Fargate test and destroy it in the same session.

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

**Seeing the costs at all.** Two things hide them:

- **Credits.** If the account has AWS credits, Cost Explorer shows net cost, and every day reads $0.00.
  To see what you used, open **Cost Explorer → Report parameters → Charge type**, choose **Exclude**,
  and select **Credit**. Cost data also lags by up to 24 hours.
- **IAM user access.** If your IAM user gets "lacks permissions" on the billing pages even though it
  has AdministratorAccess, billing access for IAM users is switched off; it is off by default. Sign in
  **once as root**, open **account menu → Account → IAM user and role access to Billing information →
  Edit**, tick **Activate IAM Access** and save. From then on use your IAM user, and keep the root
  user for the few tasks that need it.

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
- **Remove everything** (end of the project). The match bucket and, from Phase 3, the archive bucket
  must be empty before CoreStack can be deleted:

  ```powershell
  make matchday-down BUDGET_EMAIL=you@example.com
  foreach ($key in "MatchBucketName", "ArchiveBucketName") {
    $bucket = aws cloudformation describe-stacks --stack-name CoreStack --query "Stacks[0].Outputs[?OutputKey=='$key'].OutputValue" --output text
    if ($bucket -and $bucket -ne "None") { aws s3 rm "s3://$bucket" --recursive }
  }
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

## Phase 3 — Processing, match state and the archive

Phase 3 adds the consumers of the stream:

- a **processor Lambda** that keeps the match state in DynamoDB and announces every goal on EventBridge,
  which you see in a log group and as an email;
- a **Firehose** archive in S3 that Athena queries.

You check three things: a second replay changes nothing, a poisoned record ends in the DLQ while the
match keeps playing, and Athena counts shots per team. As in Phase 2, there is a free part for today
and a billed part for another day.

### What gets billed, and what does not

| Resource | Stack | Billed when | Cost for this project |
|---|---|---|---|
| Lambda `matchday-processor` | CoreStack | only when invoked | ~200 batches per replay, inside the always-free tier: $0 |
| DynamoDB table `matchday-match-state` (on-demand) | CoreStack | per read and write, plus storage | ~300 write units per replay: < $0.001; storage of ~50 small items per match: $0 |
| SQS queue `matchday-processor-dlq` | CoreStack | per request | a handful per session, inside the free tier (1M a month): $0 |
| EventBridge rule `matchday-goals`, MatchGoal events | CoreStack | $1 per million custom events | 3 goals per replay: $0 |
| SNS topic `matchday-goals` (email) | CoreStack | per email after 1,000 a month | 3 emails per replay: $0 |
| Archive bucket, Glue database and table, Athena workgroup | CoreStack | storage, per TB scanned (Athena) | ~1 MB per replay; a query costs at least 10 MB = $0.00005 |
| SSM parameter `/matchday/archive-bucket-name` | CoreStack | standard parameters are free | $0 |
| Log groups (7 days) | both | per GB | a few KB per replay: $0 |
| Event source mapping (stream → processor) | **MatchdayStack** | free; only the Lambda invocations bill | $0 |
| Firehose `matchday-archive` | **MatchdayStack** | $0.033 per GB read from the stream, **no hourly fee** | ~1 MB per replay: < $0.001 |
| **Kinesis stream `matchday-events`** | **MatchdayStack** | **every hour it exists** | **$0.018 per hour ≈ $0.43 a day ≈ $13 a month if forgotten** |

Prices: AWS price list for eu-central-1, December 2026. **The stream is still the only resource billed by
the hour.** The mapping and Firehose live in MatchdayStack because they cannot exist without the stream,
so `make matchday-down` deletes them too. A one-hour session with two replays costs about $0.03.

| Part | What you do | Billed? | Time |
|---|---|---|---|
| **A** (today) | Update CoreStack, confirm the goal email, check the console | No | ~20 min |
| **B** (another day) | Deploy MatchdayStack, replay twice, poison a record, run Athena, screenshots, **tear down** | Yes, ~$0.03 | ~45 min |

---

### Part A — Deploy the free part (CoreStack update, no hourly cost)

1. **Get the Phase 3 code** after the pull request is merged:

   ```powershell
   git switch main
   git pull
   .venv\Scripts\Activate.ps1
   make install
   make test
   ```

   (To try it before merging: `git fetch` and `git switch phase-3-processing`.)

2. **Sign in and select the profile:**

   ```powershell
   aws login --profile matchday
   $env:AWS_PROFILE = "matchday"
   ```

3. **Review the diff:**

   ```powershell
   make diff BUDGET_EMAIL=you@example.com
   ```

   Expected for **CoreStack**, additions only (the publisher and watchdog get a code update):

   - `AWS::Lambda::Function` (Processor), its role and policy:
     - Kinesis read actions on `stream/matchday-events`;
     - `dynamodb:GetItem/PutItem/UpdateItem/Query` on the table;
     - `s3:GetObject` on `matches/*`;
     - `events:PutEvents` on `event-bus/default`;
     - `sqs:SendMessage` on the DLQ;
     - plus X-Ray.
   - `AWS::DynamoDB::Table` (MatchState), `AWS::SQS::Queue` (ProcessorDlq) and its queue policy.
   - `AWS::Events::Rule` (GoalRule), `AWS::SNS::Topic` (GoalsTopic) with an email subscription and a topic
     policy, and `AWS::Logs::ResourcePolicy` for the goal log group.
   - `AWS::S3::Bucket` (ArchiveBucket) and its bucket policy, `AWS::SSM::Parameter`.
   - `AWS::Glue::Database`, `AWS::Glue::Table`, `AWS::Athena::WorkGroup`, `AWS::Athena::NamedQuery`.
   - Two `AWS::Logs::LogGroup` with 7-day retention (processor, goals).

   Expected for **MatchdayStack**: the stream, an `AWS::Lambda::EventSourceMapping`, an
   `AWS::KinesisFirehose::DeliveryStream`, a role, a policy, a log group and a log stream.
   **Do not deploy it today.**

4. **Deploy CoreStack only:**

   ```powershell
   make core-up BUDGET_EMAIL=you@example.com
   ```

   Answer `y` to the IAM question. New outputs include `MatchStateTableName`, `ProcessorDlqUrl`,
   `ArchiveBucketName`, `AthenaWorkGroupName`, `ShotsQueryId` and `GoalsTopicArn`.

5. **Confirm the goal email.** AWS sends "AWS Notification - Subscription Confirmation" for the topic
   *Matchday goals* to your budget email. Click **Confirm subscription**, or the goal emails in Part B never
   arrive.

6. **Check in the console** (region Frankfurt):
   - **Lambda → `matchday-processor`**: Python 3.13, arm64, Powertools layer. Under *Configuration →
     Triggers* there is **no trigger yet**: the event source mapping comes with MatchdayStack.
   - **DynamoDB → Tables → `matchday-match-state`**: capacity mode *On-demand*, no items.
   - **SQS → `matchday-processor-dlq`**: 0 messages.
   - **EventBridge → Rules → `matchday-goals`**: two targets, a log group and an SNS topic.
   - **Athena → Query editor**: choose workgroup **matchday** (top right). Database `matchday`,
     table `raw_events`. *Saved queries* holds "Shots per team".
   - **Kinesis → Data streams** and **Amazon Data Firehose**: both **empty**.

7. **Optional free check:** `make state MATCH=3895232` prints `No state yet for this match`, which shows
   that the table is reachable.

Part A is done. Nothing billed by the hour is running.

---

### Part B — Replay, poison, query (billed, about 45 minutes, tear down at the end)

Plan one sitting and **run the teardown (step 10) before you close the laptop**. The stream bills
from step 2 until step 10.

1. **Start of the session:**

   ```powershell
   git pull
   .venv\Scripts\Activate.ps1
   aws login --profile matchday
   $env:AWS_PROFILE = "matchday"
   ```

2. **Deploy MatchdayStack. ⏱ Billing starts here (~$0.018 per hour).**

   ```powershell
   make matchday-up BUDGET_EMAIL=you@example.com
   ```

   Takes about 2 minutes (Firehose is the slow part). Check **Lambda → `matchday-processor` →
   Triggers**: a Kinesis trigger on `matchday-events`, batch size 100, state *Enabled*.

3. **First replay at 10x** with the tail in a second terminal (as in Phase 2):

   ```powershell
   # Terminal 2
   make tail MATCH=3895232
   # Terminal 1
   make replay MATCH=3895232
   ```

   While it runs (about 11 minutes):
   - **Goal emails** arrive, in the form `Goal! Bayer Leverkusen scores at MM:SS (player). Bayer
     Leverkusen 1-0 Bayern Munich.` 📸 Screenshot one email; hide your address.
   - **CloudWatch → Log groups → `/aws/events/matchday-goals`**: one entry per goal, the full MatchGoal
     event with `emittedAt`, `processedAt` and `publishedAt`. 📸 Screenshot one, the "first second" of
     the post.
   - **DynamoDB → `matchday-match-state` → Explore table items**: the `STATE` item counts up.
     📸 Screenshot it.

4. **Read the state after the final whistle:**

   ```powershell
   make state MATCH=3895232
   ```

   Expected: `Bayer Leverkusen 3-0 Bayern Munich   Full time, ...`, shots and cards per side, the last
   5 key events and a line `fingerprint: <12 characters>`. **Write the fingerprint down.**

5. **Second replay at 60x, with a poisoned record in the middle.** Start it, wait about 30 seconds,
   then put one unreadable record on the stream:

   ```powershell
   make replay MATCH=3895232 SPEED=60
   # about 30 s later, in the second terminal:
   make poison MATCH=3895232
   ```

   The replay takes about 2 minutes. The processor fails on the poisoned record, Lambda retries it
   3 times, then sends a pointer to the DLQ and the match goes on. No goal emails arrive this time: the
   goals are already stored, so the second replay announces nothing.

6. **Same final state:**

   ```powershell
   make state MATCH=3895232
   ```

   The fingerprint must be **identical** to step 4. ✅ Done-when check 1.
   📸 Screenshot both `make state` outputs.

7. **The poisoned record in the DLQ:**

   ```powershell
   make dlq
   ```

   Expected: a line like `#1: RetryAttemptsExhausted after N invocations, 1 record(s) on
   shardId-000000000000`, the sequence numbers, and
   `data: {"matchId": "3895232", "hello": "I am not an event envelope"}`. Splitting the batch can leave a
   few good records next to the poisoned one; they were already applied in the first attempt. The DLQ
   message holds only the pointer; the command reads the data back from the stream.
   ✅ Done-when check 2. 📸 Screenshot it, plus **SQS → `matchday-processor-dlq` → Send and receive
   messages → Poll for messages** with the message body.
   Optional: **CloudWatch → Metrics → Matchday → `service` → `RecordsFailed`**, statistic **Sum**,
   shows the failures, and so does **AWS/Lambda → `Errors`** for `matchday-processor` (4: one attempt
   and 3 retries). Use Sum, not Average or a `COUNT()` query, which counts data points.

8. **Shots per team in Athena.** Firehose writes every 60 seconds, so wait a minute after the replay:

   ```powershell
   make shots
   ```

   Expected: one row per team, e.g. `3895232  Bayer Leverkusen  <shots>  3`. The shot counts match the
   `make state` output: both replays are in the archive, but the query counts distinct events.
   ✅ Done-when check 3. 📸 Screenshot it, or run the saved query "Shots per team" in the Athena console
   (workgroup **matchday**) and screenshot the result.
   Optional: **S3 → archive bucket → `raw/dt=.../`** shows the gzipped files.

9. **Save the numbers** in `docs/posts/phase-3/notes.md`: the fingerprint, the DLQ output, the Athena
   rows and data scanned, and the `EmitToProcessMs` metric (CloudWatch → Metrics → Matchday, statistic
   *p95*).

10. **Tear down. ⏱ Billing stops here.** Wait until step 8 has worked (Firehose loses data that is
    still in its buffer when it is deleted), then:

    ```powershell
    make matchday-down BUDGET_EMAIL=you@example.com
    aws kinesis list-streams --region eu-central-1
    aws firehose list-delivery-streams --region eu-central-1
    ```

    Both lists must be empty. CoreStack stays: state, DLQ, archive and Athena keep working at no
    hourly cost, so `make state`, `make dlq` and `make shots` still work tomorrow. `make dlq` shows
    the pointer, but the record data is gone with the stream.

#### When to tear down

- **Always at the end of the session**, as soon as the checks and screenshots are done.
- **Not in the 60 seconds after a replay**: Firehose flushes its buffer once a minute. Run `make shots`
  first; when it shows rows, the archive is complete.
- **Before a break of more than an hour.** Deploying again takes about 2 minutes.
- **If something goes wrong mid-replay**, stop the execution in the Step Functions console, then run
  `make matchday-down`.
- **Safety net:** the watchdog emails you after 6 hours of MatchdayStack.
- **For a fresh demo later:** `make reset-state MATCH=3895232` deletes the stored state of that match
  (free, CoreStack only). Then the next replay sends the goal emails again.

📸 Before closing: screenshots and numbers go to `docs/posts/phase-3/`.

---

## Phase 4 — My own xG model

Phase 4 gives every shot an expected-goals (xG) value: the probability that it becomes a goal. The
model is a logistic regression trained **on your laptop** on 66,000 free StatsBomb shots. It is exported as
a handful of numbers (`services/common/xg_model.json`), and the processor Lambda computes xG from them
in pure Python. There is no ML endpoint, so nothing new bills. Design choices are in
[ADR 0005](adr/0005-xg-model.md).

You check that the live state shows xG next to the score. The model, its Brier score and the
calibration plot are already committed, so training it yourself is optional.

### What gets billed, and what does not

| Part | Where | Billed when | Cost for this project |
|---|---|---|---|
| Training (download, fit, plots) | your laptop | never | $0; about 8 GB of downloads |
| xG in `matchday-processor` | CoreStack | only when invoked (no new resources) | a few microseconds per shot: $0 |
| xG counters in the STATE item | CoreStack | per write, as in Phase 3 | same number of writes as Phase 3: < $0.001 per replay |
| **Kinesis stream `matchday-events`** | **MatchdayStack** | **every hour it exists** | **$0.018 per hour**, as in Phases 2 and 3 |

Prices: AWS price list for eu-central-1, January 2027. A SageMaker real-time endpoint for the same model
would bill every hour it exists, even idle (see ADR 0005). Here, the stream stays the only
hourly cost. One replay session costs about $0.02.

| Part | What you do | Billed? | Time |
|---|---|---|---|
| **A** (today) | Optional: train the model yourself. Update CoreStack | No | ~10 min, +10 min to train |
| **B** (another day) | Deploy MatchdayStack, reset the state, one replay, `make state`, screenshots, **tear down** | Yes, ~$0.02 | ~30 min |

---

### Part A — Train (optional) and deploy the free part

1. **Get the Phase 4 code** after the pull request is merged:

   ```powershell
   git switch main
   git pull
   .venv\Scripts\Activate.ps1
   make install
   make test
   ```

2. **Optional: reproduce the model.** It needs the training libraries (scikit-learn, matplotlib and
   Jupyter). Install them in the venv; they never go to Lambda:

   ```powershell
   python -m pip install -r requirements-model.txt
   make shots-data
   make train-xg
   ```

   `make shots-data` reads every men's match in the StatsBomb open data (about 2,650). It streams about
   8 GB and keeps only the shots: about 45 MB in `data/shots/`, which is git-ignored. It took about 5
   minutes on a fast connection. If it is interrupted, run it again: it skips what it already has.

   `make train-xg` prints the Brier scores and rewrites `services/common/xg_model.json`,
   `model/results/` and `tests/fixtures/xg_known_shots.json`. Expected:

   ```text
   Trained on 52,435 shots from 2,094 matches; tested on 14,143 shots from 557 matches.
     mine       Brier 0.0802  log loss 0.2803
     statsbomb  Brier 0.0750  log loss 0.2631
     constant   Brier 0.0955  log loss 0.3400
   ```

   Training is deterministic: `git status` then shows changes only in the training date, or in the
   numbers if StatsBomb has added matches since. To browse the results, run
   `python -m jupyter notebook model/train_xg.ipynb`; `make notebook` re-runs it in place.

3. **Sign in, review the diff and deploy CoreStack:**

   ```powershell
   aws login --profile matchday
   $env:AWS_PROFILE = "matchday"
   make diff BUDGET_EMAIL=you@example.com
   make core-up BUDGET_EMAIL=you@example.com
   ```

   Expected diff: **no new resources**. The processor's code asset changes (it now contains
   `xg_model.json`), and the goal rule's email template gains `xgText`. If MatchdayStack is not
   deployed, the diff lists it as new; **do not deploy it today**.

Part A is done. Nothing billed by the hour is running.

---

### Part B — Replay with xG (billed, about 30 minutes, tear down at the end)

1. **Start of the session:** `git pull`, activate the venv, `aws login --profile matchday`,
   `$env:AWS_PROFILE = "matchday"`.

2. **Reset the stored match.** The Phase 3 replays left the state of match 3895232 in DynamoDB. Every
   event would count as a duplicate, and no xG would be added. This step is free:

   ```powershell
   make reset-state MATCH=3895232
   ```

3. **Deploy MatchdayStack. ⏱ Billing starts here (~$0.018 per hour).**

   ```powershell
   make matchday-up BUDGET_EMAIL=you@example.com
   ```

4. **One replay at 10x** (about 11 minutes), with `make tail MATCH=3895232` in a second terminal if you
   like:

   ```powershell
   make replay MATCH=3895232
   ```

   The goal emails now name the chance: `Goal! Bayer Leverkusen scores at 17:35 (Josip Stanišić,
   xG 0.16). Bayer Leverkusen 1-0 Bayern Munich.` 📸 Screenshot one; hide your address.

5. **xG next to the score:**

   ```powershell
   make state MATCH=3895232
   ```

   Expected at full time:

   ```text
   Bayer Leverkusen 3-0 Bayern Munich   Full time, clock 95:41, period 2
   xG:                1.01 - 0.87
   shots (on target): 14 (9) - 9 (1)
   ...
      94:38  Shot           Bayer Leverkusen   Jeremie Frimpong         Goal  GOAL  xG 0.00
   ```

   Three goals from chances worth about one: StatsBomb's own xG says 1.03 - 0.62.
   ✅ Done-when check. 📸 Screenshot it. Also screenshot **DynamoDB → `matchday-match-state` → the STATE
   item**, which shows `homeXg` and `awayXg`, and one shot item with its `xg`.

6. **Tear down. ⏱ Billing stops here.**

   ```powershell
   make matchday-down BUDGET_EMAIL=you@example.com
   aws kinesis list-streams --region eu-central-1
   aws firehose list-delivery-streams --region eu-central-1
   ```

   Both lists must be empty.

#### When to tear down

The same rules as Phase 3: at the end of the session, not in the 60 seconds after a replay (Firehose),
and before any break longer than an hour. The watchdog emails you after 6 hours.

📸 Before closing: screenshots go to `docs/posts/phase-4/`. Write the numbers in
`docs/posts/phase-4/notes.md`.

---

## Phase 5 — The live fan page

Phase 5 puts the match on a public web page: score, event feed and an xG race chart, updated live over
a WebSocket while the replay runs. A browser that opens late first loads the current state, then
follows along. Design choices are in [ADR 0006](adr/0006-fan-page.md).

What is new:

- **In CoreStack:** an AppSync Events API (the processor publishes to `/matches/{matchId}`) and a
  catch-up Lambda with a function URL that only CloudFront can call.
- **A third stack, FanStack:** a private S3 bucket with the page (`web/`) behind a CloudFront
  distribution. You subscribe the distribution to CloudFront's **flat-rate Free plan** in the console.
  The plan includes WAF with an IP rate limit at $0, and it never bills overage.

### What gets billed, and what does not

| Part | Where | Billed when | Cost for this project |
|---|---|---|---|
| AppSync Events API | CoreStack | per operation (publish, delivery, connection minute) | about 100 publishes per replay, times the open browsers: far below a cent. Nothing while idle |
| Catch-up Lambda + its DynamoDB reads | CoreStack | per request | a few requests per viewer, cached 2 s at the edge: $0 |
| CloudFront + WAF | FanStack | **never** on the Free plan (1M requests and 100 GB a month included, no overage charges) | $0 |
| S3 site bucket | FanStack | per GB stored and per request | 4 small files: $0 |
| **Kinesis stream `matchday-events`** | **MatchdayStack** | **every hour it exists** | **$0.018 per hour**, as before |

Prices: AWS price list for eu-central-1, January 2027. Check the AppSync and CloudFront pricing pages
if in doubt. The public API key can only subscribe, and it expires 7 days after each `make core-up`.
The $5 budget alert stays on.

**Before you subscribe, the distribution bills pay-as-you-go** (inside CloudFront's always-free
allowance for a page like this). Subscribe in the same session as Part A, step 4.

| Part | What you do | Billed? | Time |
|---|---|---|---|
| **A** (today) | Update CoreStack, deploy FanStack, subscribe it to the Free plan, upload the page | No | ~30 min (CloudFront takes a few minutes to deploy) |
| **B** (another day) | Deploy MatchdayStack, reset the state, replay with two browsers open and record, join late, measure, **tear down** | Yes, ~$0.02 | ~30 min |

---

### Part A — Deploy the free part and the page

1. **Get the Phase 5 code** after the pull request is merged: `git switch main`, `git pull`, activate the
   venv, `make install`, `make test`.

2. **Try the page locally first** (no AWS). It plays the processor's recorded messages for the test
   match:

   ```powershell
   make web-local
   ```

   Open <http://localhost:8000/?demo=1>: the score runs up to 3:0, the xG race grows, and the feed fills
   from the top. Stop the server with Ctrl+C.

3. **Sign in, review the diff and deploy CoreStack:**

   ```powershell
   aws login --profile matchday
   $env:AWS_PROFILE = "matchday"
   make diff BUDGET_EMAIL=you@example.com
   make core-up BUDGET_EMAIL=you@example.com
   ```

   Expected diff in CoreStack: **new** `AWS::AppSync::Api`, `ApiKey` and `ChannelNamespace`, the
   `matchday-catchup` function with its role, log group and `AWS::Lambda::Url`, and the SSM parameter
   `/matchday/catchup-url-domain`. The processor gains `EVENTS_HTTP_DOMAIN` and `appsync:EventPublish`.
   FanStack and MatchdayStack show as new: **deploy only CoreStack in this step.**

   Every later `make core-up` shows the API key's `Expires` changing. That is intended: each deploy
   renews the key for another 7 days.

4. **Deploy FanStack** (about 5 minutes; CloudFront creates the distribution):

   ```powershell
   make fan-diff BUDGET_EMAIL=you@example.com
   make fan-up BUDGET_EMAIL=you@example.com
   ```

   Expected: one bucket, one distribution, two origin access controls, two Lambda permissions (both for
   `cloudfront.amazonaws.com`, limited to this distribution) and three SSM parameters. The output
   `FanStack.FanPageUrl` is your page's address.

5. **Subscribe the distribution to the Free plan** (console, once):
   1. Open **CloudFront → Distributions** and select the distribution with the comment *Matchday in the
      Cloud: fan page*.
   2. Choose the option to change its **pricing plan** and pick **Free**. If the console lists features
      to turn off first, note them for the troubleshooting table and tell me. FanStack was built to
      avoid the ones known to block the plan: no OAI, no custom cache or response-header policies.
   3. In the plan's **security** settings, keep the recommended protections and turn on **rate
      limiting** (IP-based). The default threshold is fine for a fan page. The console turns both on
      in **Monitor mode**, where they only count requests. Switch **rate limiting to block** (the
      distribution's **Security** tab, *Enable/Disable protections*; or in **WAF & Shield → Web ACLs
      → Global (CloudFront)**, the rate-based rule's action from *Count* to *Block*). Keep the core
      protections in monitor mode for a day and check the sampled requests before you block them too.
   4. Open **WAF & Shield → Web ACLs**, switch the region to **Global (CloudFront)**, open the web ACL
      the plan created, and copy its **ARN**.

   From now on, **always pass that ARN** when you deploy FanStack, or CloudFormation would remove the web
   ACL from the distribution:

   ```powershell
   make fan-diff BUDGET_EMAIL=you@example.com FAN_WEB_ACL=arn:aws:wafv2:us-east-1:...
   ```

   The first time, the diff shows one change: **`WebACLId` added** to the distribution. That is
   expected. The console attached the web ACL directly to the distribution, but `cdk diff` compares
   against the template CloudFormation last deployed, which has no web ACL yet. Record it in the
   template:

   ```powershell
   make fan-up BUDGET_EMAIL=you@example.com FAN_WEB_ACL=arn:aws:wafv2:us-east-1:...
   ```

   CloudFormation sets the same web ACL the distribution already has, so nothing changes for
   visitors. After this, `make fan-diff` with the ARN shows **no differences**. Without the ARN it
   would show `WebACLId` *removed*: never deploy that.

   Keep the ARN next to your budget email. It is not secret, but it contains your account ID, so
   keep it out of screenshots and commits.

   📸 Screenshot the distribution's pricing plan and security settings (hide the account ID).

6. **Upload the page and open it:**

   ```powershell
   make web-up
   make fan-url MATCH=3895232
   ```

   Open the printed link. It shows "Live" at the top right, which means the WebSocket subscription to
   AppSync works. What the page shows below that depends on DynamoDB:
   - **If you replayed the match in Phase 3 or 4** (most likely): the final state of that replay,
     3:0 at full time with every goal, card and shot. The catch-up endpoint reads the stored state,
     which stays in the CoreStack table between sessions. So this already proves that CloudFront,
     the function URL and DynamoDB work together. Part B step 2 (`make reset-state`) clears it
     before the live run.
   - **If the match was never replayed:** *Waiting for kick-off*.

7. **Optional: raise the Lambda concurrency quota.** Your account allows 10 concurrent Lambda
   executions in total. It is enough for this project with the 2-second cache, and the project does not
   depend on more. If you want headroom: **Service Quotas → AWS Lambda → Concurrent executions →
   Request increase** to 1,000 (free; it can take a few days).

Part A is done. Nothing billed by the hour is running; the page is public and costs nothing while idle.

---

### Part B — Watch a replay live (billed, about 30 minutes, tear down at the end)

1. **Start of the session:** `git pull`, activate the venv, `aws login --profile matchday`,
   `$env:AWS_PROFILE = "matchday"`.

2. **Reset the stored match** (free). Otherwise every event is a duplicate, and the page shows the final
   state from the start:

   ```powershell
   make reset-state MATCH=3895232
   ```

3. **Deploy MatchdayStack. ⏱ Billing starts here (~$0.018 per hour).**

   ```powershell
   make matchday-up BUDGET_EMAIL=you@example.com
   ```

4. **Open two browsers** with the page (for example Chrome and Edge, or a laptop and your phone), side
   by side. Start your screen recording (Windows: **Win+Alt+R** with the Xbox Game Bar, or the Snipping
   Tool's video mode).

5. **Start the replay at 10x** (about 11 minutes):

   ```powershell
   make replay MATCH=3895232
   ```

   Both pages update at the same moment: the clock, the feed, the xG race. The line under *Live feed*
   shows "Pitch → this screen" per update.
   ✅ Done-when check 1: two browsers watch the same replay live.

6. **Join late.** About 7 minutes into the replay (match minute 60 or later at 10x), open a **third**
   browser window (a private window works) with the same link. It must show the current score, xG and
   feed at once, then keep updating.
   ✅ Done-when check 2. 📸 Screenshot it, with the match clock visible.

7. **At full time:** 📸 screenshot the page (3:0, xG 1.01 – 0.87, the race chart), and stop the
   recording. Note the page's median "pitch → this screen" value.

8. **Measure the latency** (CloudWatch metrics arrive about a minute after the last batch):

   ```powershell
   make latency MINUTES=30
   ```

   It prints p50, p95 and p99 of `EmitToProcessMs` and `EmitToPublishMs` over the last 30 minutes.
   ✅ Done-when check 3: send me the numbers; they go into the README.
   📸 Optional: **CloudWatch → Metrics → All metrics → Matchday → service → `EmitToPublishMs`**,
   statistic *p95*, period *30 minutes*. Also check **`PublishFailed`** with statistic *Sum* (expected 0).

9. **Tear down. ⏱ Billing stops here.**

   ```powershell
   make matchday-down BUDGET_EMAIL=you@example.com
   aws kinesis list-streams --region eu-central-1
   aws firehose list-delivery-streams --region eu-central-1
   ```

   Both lists must be empty. **FanStack stays up**: it costs nothing, and the page keeps showing the
   final state from DynamoDB.

#### When to tear down

- **MatchdayStack:** the same rules as Phases 3 and 4. Tear it down at the end of the session, not in
  the 60 seconds after a replay (Firehose), and before any break longer than an hour.
- **FanStack and CoreStack:** they stay up between sessions.
- **End of the project:** a distribution on the Free plan can't be deleted right away. First cancel the
  plan (CloudFront console, the distribution's pricing plan). After the current billing cycle ends,
  empty the site bucket, then run `npx aws-cdk@2.1151.0 destroy FanStack -c budgetEmail=...`.

📸 Before closing: the recording and screenshots go to `docs/posts/phase-5/`. Write the numbers in
`docs/posts/phase-5/notes.md`.

---

## Phase 6 — Limits, costs and lessons

Phase 6 answers three questions: at what event rate does the 1-shard design break, what does one
replayed match cost in cents, and which parts would move to containers or Flink. Design choices are in
[ADR 0007](adr/0007-load-test-and-fargate.md) (load test and Fargate) and
[ADR 0008](adr/0008-goal-commentary-bedrock.md) (goal commentary). Method and result tables:
[load-test.md](load-test.md), [costs.md](costs.md), [serverless-vs-production.md](serverless-vs-production.md).

What is new:

- **In CoreStack (free while idle):** the load generator Lambda `matchday-loadgen`, and the goal
  commentary Lambda `matchday-commentary` (a third target on the MatchGoal rule), with its own layer
  that carries the Anthropic SDK. `make core-up` builds the layer first (pip, no Docker; the first time
  takes a minute or two, later runs skip it).
- **A fourth stack, LoadTestStack (billed per hour, deploy only for Part D):** a VPC with one public
  subnet and no NAT gateway, an ECS cluster and one small Fargate task that reads the stream.
- **New mapping settings for MatchdayStack:** `PROCESSOR=off` pauses the Lambda consumer,
  `BATCH_SIZE` and `BATCH_WINDOW` change its batching. Without them, `make matchday-up` deploys exactly
  what Phase 5 deployed.
- **New commands:** `make commentary-check`, `make cost`, `make load-test`, `make load-report`,
  `make loadtest-up`, `make loadtest-down`, and `make tracking` (local preview).

### What gets billed, and what does not

| Part | Where | Billed when | Cost for this project |
|---|---|---|---|
| Lambdas `matchday-loadgen` and `matchday-commentary`, the layer | CoreStack | per invocation | $0 while idle; a load test ~$0.006, commentary < $0.001 per match |
| Bedrock, Claude Haiku 5.5 | — | per token | 3 goals: < $0.001 per replay |
| Cost Explorer API | — | **$0.01 per call** | `make cost` makes 2 calls: $0.02 |
| **Kinesis stream `matchday-events`** | **MatchdayStack** | **every hour it exists** | **$0.018 per hour**, as before; the load test adds ~$0.004 in PUT units and ~$0.004 of Firehose |
| **Fargate task + its public IPv4 address** | **LoadTestStack** | **every hour the task runs** | **~$0.016 per hour** (0.25 vCPU and 0.5 GB arm64, plus $0.005 for the IPv4 address) |
| VPC, subnet, internet gateway, ECS cluster, log group | LoadTestStack | never (no NAT gateway, no endpoints) | $0 |

Prices: AWS Price List for eu-central-1, read on 2 January 2027; Bedrock from the Bedrock pricing page
(check it, see [costs.md](costs.md)). The $5 budget alert stays on.

| Part | What you do | Billed? | Time |
|---|---|---|---|
| **A** (today) | Update CoreStack, enable Bedrock model access, test the commentary, get the 1 January cost | $0.02 (Cost Explorer) | ~20 min |
| **B** (a day with **no other session**) | One clean replay with AI commentary on the page, **tear down**; the next day `make cost` for that day | ~$0.03, plus $0.02 the next day | ~30 min |
| **C + D** (another day, one session) | Lambda load test, then the Fargate load test, **tear down both stacks** | ~$0.05 | ~45 min |
| **E** (optional, in the C + D session) | Replay with `BATCH_WINDOW=0`: is it under a second? | in the same hour | ~15 min |

Keep Part B on a day of its own: Cost Explorer works per day, so any other session that day would be
counted as part of "one match".

---

### Part A — Deploy the free part and test the commentary

1. **Get the Phase 6 code** after the pull request is merged: `git switch main`, `git pull`, activate
   the venv, `make install`, `make test`.

2. **Preview the tracking data** (no AWS):

   ```powershell
   make tracking
   ```

   It prints the first frames of a synthetic match: the ball's position, 11 players per team, about
   570 bytes per frame.

3. **Bedrock model access** (console, once, only if asked):

   Bedrock no longer has a *Model access* page to request from: serverless models that are offered in
   the region are enabled by default. Anthropic models can still ask for a short **use-case form** the
   first time. To get it out of the way, open **Amazon Bedrock** in **eu-central-1 (Frankfurt)** →
   **Model catalog** → **Claude Haiku 5.5**, and open it in the **playground**. If a form appears, describe
   the use as *a hobby project that writes one sentence of football commentary per goal from match data*.
   If no form appears, there is nothing to do.

   In Frankfurt, Claude Haiku 5.5 runs through **cross-region inference**: the function calls the **EU inference
   profile** `eu.anthropic.claude-haiku-5-5`, and Bedrock serves each request in one of six EU regions, not necessarily Frankfurt. That is fine for
   public match facts and needs nothing from you; billing stays in your account and in eu-central-1.
   Details in [ADR 0008](adr/0008-goal-commentary-bedrock.md).

   Without access, nothing breaks: the page shows goals without commentary, and the function counts
   `CommentaryFailed`.

4. **Sign in, review the diff and deploy CoreStack:**

   ```powershell
   aws login --profile matchday
   $env:AWS_PROFILE = "matchday"
   make diff BUDGET_EMAIL=you@example.com
   make core-up BUDGET_EMAIL=you@example.com
   ```

   Expected diff in CoreStack: **new** functions `matchday-loadgen` and `matchday-commentary` with their
   roles and log groups, a **layer version** (the commentary layer), one more **target** on the
   MatchGoal rule and a Lambda permission for `events.amazonaws.com`. The commentary role has
   `bedrock:InvokeModel` on the EU inference profile for Claude Haiku 5.5 and, only through that profile, on the model in the EU regions. LoadTestStack shows as new:
   **deploy only CoreStack in this step.**

5. **Test the commentary** against the last goal stored from Phase 5 (free, one model call):

   ```powershell
   make commentary-check MATCH=3895232
   ```

   Expected: `AI commentary: …` with one factual sentence about Jeremie Frimpong's goal in minute 94.
   If it says *already has a commentary*, it worked before: the text is written once per goal. If it
   says *no stored goal*, the state was reset: it will be tested in Part B instead.
   📸 Screenshot the output.

6. **Get the cost of 1 January** (Phases 3, 4 and 5; $0.02):

   ```powershell
   make cost DAY=2027-01-01
   ```

   It prints costs by service for the `project=matchday` tag and for the whole account, credits and
   refunds excluded. Send me the two totals; they go into [costs.md](costs.md).

7. **Switch the WAF rate limit to block** (if you haven't yet, see Phase 5 Part A, step 5.3): the Phase 5
   screenshot shows *Rate limiting: Enabled, Monitor mode*. In monitor mode the rule only counts.

---

### Part B — One clean replay, then its cost (billed, about 30 minutes, tear down at the end)

Do this on a day with **no other Matchday session**.

1. **Start of the session:** `git pull`, activate the venv, `aws login --profile matchday`,
   `$env:AWS_PROFILE = "matchday"`.

2. **Reset the stored match** (free), so the replay stores and comments every goal again:

   ```powershell
   make reset-state MATCH=3895232
   ```

3. **Deploy MatchdayStack. ⏱ Billing starts here (~$0.018 per hour).**

   ```powershell
   make matchday-up BUDGET_EMAIL=you@example.com
   ```

4. **Open the page** (`make fan-url MATCH=3895232`) and **start the replay at 10x**:

   ```powershell
   make replay MATCH=3895232
   ```

   A second or two after each goal, a line labelled **AI commentary** appears under it.
   📸 Screenshot the feed with all three goals and their commentary at full time.

5. **Tear down. ⏱ Billing stops here.**

   ```powershell
   make matchday-down BUDGET_EMAIL=you@example.com
   aws kinesis list-streams --region eu-central-1
   ```

   The list must be empty. Note the date (UTC).

6. **The next day or later** (Cost Explorer needs up to 24 hours), get that day's cost:

   ```powershell
   make cost DAY=<the date of step 5, YYYY-MM-DD>
   ```

   ✅ Done-when check 2: send me the two totals; the project-tag total is "what one replayed match costs".
   📸 Screenshot the output.

---

### Part C — Lambda load test (billed, about 20 minutes)

1. **Start of the session** as in Part B, step 1. Check that no other stack is up:
   `aws cloudformation list-stacks --region eu-central-1 --stack-status-filter CREATE_COMPLETE UPDATE_COMPLETE`
   lists CoreStack and FanStack only.

2. **Deploy MatchdayStack. ⏱ Billing starts here (~$0.018 per hour).**

   ```powershell
   make matchday-up BUDGET_EMAIL=you@example.com
   ```

3. **Run the load test** (7 steps of 60 s, 20 s apart, about 10 minutes):

   ```powershell
   make load-test
   ```

   Each line is one step: offered vs accepted records per second, throttled records, put latency. From
   about 40 matches on, expect **throttled** to go above 0. Leave the window open; copy the table.

4. **Two minutes after the last step**, read the per-minute view:

   ```powershell
   make load-report LOAD_MINUTES=15
   ```

   Columns: records in, write and read throttling, the processor's iterator age (`λ age s`), its frames
   per second (`λ fr/s`). A consumer that can't keep up shows a growing `λ age s`.
   ✅ Done-when check 1 (Lambda half): send me both tables. 📸 Optional: **Kinesis → `matchday-events` →
   Monitoring**, *Incoming data (Count)* and *Write throughput exceeded*.

5. **Optional second run** if the Lambda fell behind before the shard throttled: redeploy with bigger
   batches and run the test again.

   ```powershell
   make matchday-up BUDGET_EMAIL=you@example.com BATCH_SIZE=1000
   make load-test
   ```

   Wait 2 minutes after it ends, then run `make load-report LOAD_MINUTES=15` again.

Go straight on to Part D; the stream stays up.

---

### Part D — Fargate load test (billed, about 20 minutes, tear down both stacks at the end)

1. **Pause the Lambda consumer** (the stream stays; the mapping is disabled):

   ```powershell
   make matchday-up BUDGET_EMAIL=you@example.com PROCESSOR=off
   ```

   The diff shows only the event source mapping changing to `Enabled: false`.

2. **Deploy LoadTestStack. ⏱ Fargate billing starts here (~$0.016 per hour).**

   ```powershell
   make loadtest-up BUDGET_EMAIL=you@example.com
   ```

   About 3 minutes. Then check **ECS → Clusters → `matchday-loadtest` → Services →
   `matchday-fargate-consumer`**: one task **Running**. Its log (**Logs** tab, or CloudWatch log group
   `/ecs/matchday-fargate-consumer`) prints a line every 10 s.

3. **Run the same load test again**, then the report:

   ```powershell
   make load-test
   make load-report LOAD_MINUTES=15
   ```

   Now watch `F fr/s` (frames the task consumed per second), `F behind s` (how far it trails the
   newest record) and `F thr` (read throttling). The task's log also shows the top distance covered by
   a player of `load-01`, the in-memory state a Lambda can't keep.
   ✅ Done-when check 1 (Fargate half): send me both tables. 📸 Screenshot the task's log lines.

4. **Tear down both stacks. ⏱ Billing stops here.** Fargate first, then the stream:

   ```powershell
   make loadtest-down BUDGET_EMAIL=you@example.com
   make matchday-down BUDGET_EMAIL=you@example.com
   aws kinesis list-streams --region eu-central-1
   aws ecs list-clusters --region eu-central-1
   ```

   Both lists must be empty (no `matchday-loadtest` cluster).

   The next time you deploy MatchdayStack, use plain `make matchday-up` again: without `PROCESSOR=off`,
   the Lambda consumer is enabled.

---

### Part E — Optional: is it under a second? (in the Part C + D session)

Phase 5 measured p95 emitted → published at 2.1 s, mostly the 1 s batch window plus the publisher's
batching. Before step 4 of Part D, with the stream still up:

```powershell
make loadtest-down BUDGET_EMAIL=you@example.com
make reset-state MATCH=3895232
make matchday-up BUDGET_EMAIL=you@example.com BATCH_WINDOW=0
make replay MATCH=3895232
make latency MINUTES=15
```

Then tear down with `make matchday-down BUDGET_EMAIL=you@example.com`. Send me the latency numbers.

---

#### When to tear down

- **LoadTestStack:** at the end of Part D, always in the same session. The stack watchdog only watches
  MatchdayStack, so a forgotten Fargate task would run at ~$0.39 a day.
- **MatchdayStack:** as in every phase, at the end of the session.
- **CoreStack and FanStack:** stay up; they cost nothing while idle.

#### End of the project

When the series is done and you want a clean account:

1. `make loadtest-down` and `make matchday-down` (if up).
2. **FanStack:** cancel the CloudFront Free plan first (the distribution's pricing plan). After the
   current billing cycle ends, empty the site bucket, then
   `npx aws-cdk@2.1151.0 destroy FanStack -c budgetEmail=you@example.com`.
3. **CoreStack:** empty the match bucket and the archive bucket (S3 console, *Empty*), then
   `npx aws-cdk@2.1151.0 destroy CoreStack -c budgetEmail=you@example.com`. The DynamoDB table and log
   groups go with it.
4. Optional: the CDK bootstrap stack `CDKToolkit` (a few cents a month): empty its bucket, then delete
   the stack in the CloudFormation console.

📸 Before closing: the screenshots go to `docs/posts/phase-6/`. Write the numbers in
`docs/posts/phase-6/notes.md`.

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
| `make matchday-up` fails: `Parameters: [ssm:/matchday/archive-bucket-name] cannot be found` | CoreStack is older than Phase 3: run Phase 3 Part A, step 4 (`make core-up`) first |
| `make matchday-up` fails on the event source mapping: function `matchday-processor` not found, or the role lacks permissions | Same cause: deploy the Phase 3 CoreStack first |
| No goal emails | Confirm the *Matchday goals* subscription (Phase 3 Part A, step 5) and check spam. On a second replay no emails arrive by design: the goals are already stored (`make reset-state` for a fresh run) |
| `make state` shows `No state yet` after a replay | Check **Lambda → `matchday-processor` → Monitor → Logs**: a `NoSuchKey` error means the match file is missing, so run `make upload MATCH=<id>`. Also check that the trigger is *Enabled* |
| The fingerprint changed between two replays | Note it for the post and compare the two `make state` outputs. Something was counted twice or reset in between (`make reset-state`) |
| `make dlq` says the DLQ is empty | The retries take up to a minute; try again. Messages read in the last 30 s are hidden briefly |
| `make shots` prints no rows | Firehose writes every 60 s: wait a minute. Check **S3 → archive bucket → raw/**. Errors from Firehose land in `errors/` and in the log group `/aws/kinesisfirehose/matchday-archive` |
| Athena: `Query exhausted resources` or `bytes scanned limit` | The workgroup cancels queries over 100 MB. The archive is about 1 MB per replay, so check the query filters |
| `make state` shows no xG line or `xG: 0.00 - 0.00` after a replay | The match was already stored before Phase 4, so every event counted as a duplicate: `make reset-state MATCH=3895232`, then replay again. Also check that CoreStack is updated (Phase 4 Part A, step 3) |
| `make shots-data` or `make train-xg`: `No module named 'sklearn'` (or numpy) | `python -m pip install -r requirements-model.txt` in the active venv |
| `make fan-up` fails: `Parameters: [ssm:/matchday/catchup-url-domain] cannot be found` | CoreStack is older than Phase 5: run Phase 5 Part A, step 3 (`make core-up`) first |
| `make web-up` says `/matchday/fan-site-bucket-name not found` | FanStack is not deployed: Phase 5 Part A, step 4 |
| `make fan-diff` wants to remove `WebACLId` | You left out `FAN_WEB_ACL=<arn>`. Don't deploy; run it again with the ARN (Phase 5 Part A, step 5) |
| The page says *Could not reach the match server* | The `/api/*` request failed. Open `https://<your domain>/api/matches/3895232` in the browser: a 404 with `"no state for this match yet"` is fine (no replay yet); `403 Forbidden` means the function URL rejected CloudFront, so check FanStack's two Lambda permissions in **Lambda → `matchday-catchup` → Configuration → Permissions** |
| The page shows *Live updates not configured* | The catch-up Lambda has no AppSync settings: CoreStack is older than Phase 5, run `make core-up` |
| The page says *Reconnecting…* all the time | The API key expired (7 days after the last `make core-up`): run `make core-up` and reload the page |
| The page never updates during a replay, but `make state` does | Check **CloudWatch → Matchday → `PublishFailed`** and the processor log for `Live message not published`. An `AccessDenied` means the processor's role lacks `appsync:EventPublish`: deploy CoreStack again |
| The page shows the final score as soon as it opens | The state from an earlier replay is still stored: `make reset-state MATCH=3895232` before the next replay |
| `make core-up` fails: `... Run \`make layers\` first` or a pip error while building the layer | The commentary layer is built with pip: check the internet connection and run `make layers` on its own to see the error. `python -m infra.build_layers --force` rebuilds it from scratch |
| `make commentary-check`: `No commentary (failed): CommentaryError('API error 403')` or *access* in the log | Model access is missing: open Claude Haiku 5.5 in the Bedrock playground in eu-central-1 and submit the use-case form if it asks (Phase 6 Part A, step 3) |
| `make commentary-check`: `CommentaryError('API error 404')` with no text after it | CoreStack still has the first version (bedrock-mantle endpoint, which doesn't offer Claude Haiku 5.5 in Frankfurt): `git pull` and `make core-up` |
| `make commentary-check`: `API error 400` or `404` with a message | Bedrock's message says what it rejected (model ID, parameter, access). Send me the line |
| `make commentary-check`: `Task timed out after 30.00 seconds` | CoreStack is from before the fix (the function had 256 MB and loaded the SDK inside the request): `git pull` and `make core-up`. The function now has 1024 MB and 60 s |
| `make commentary-check`: `Function not found: matchday-commentary` | CoreStack is older than Phase 6: Part A, step 4 |
| No *AI commentary* lines on the page, goals are fine | Check **CloudWatch → Matchday → `CommentaryFailed`** and the log group `/aws/lambda/matchday-commentary`. The goal item may already have a commentary from an earlier run: `make reset-state` before the replay |
| `make load-test` fails: `Stream matchday-events not found` in the step result | MatchdayStack is not deployed (Part C, step 2) |
| `make load-test` shows `late` above 0 from a low step on | The Lambda couldn't send fast enough, not Kinesis. Note it; the steps above it measure the Lambda, not the shard |
| `make load-report` shows only `-` | CloudWatch needs 1–2 minutes; try again. Check `LOAD_MINUTES` covers the test |
| Fargate task stops right after it starts | Check `/ecs/matchday-fargate-consumer`: `ResourceNotFoundException` means the stream is not deployed. Deploy MatchdayStack first, then `make loadtest-up` |
| Fargate task stays in *Provisioning* or fails with `CannotPullContainerError` | The task needs its public IP to pull the public image: check the service's network configuration has *Public IP: ENABLED* (the stack sets it); redeploy with `make loadtest-up` |
| The WAF shows *Rate limiting: Enabled, Monitor mode* | Monitor mode only counts. Switch the rate-based rule to block (Phase 5 Part A, step 5.3). The web ACL's ARN doesn't change, so FanStack needs no deploy |
| `make cost` shows every service at $0.0000 | The day has no usage yet (up to 24 h delay), or the cost allocation tag is not active (Step 9) for the project column |
