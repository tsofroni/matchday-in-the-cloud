# Phase 0 post notes – Kick-off

**Post angle:** "I'm rebuilding matchday in the cloud, in public. Here's the plan and the honest gap to the
real thing."

## Story beats

1. Why: AWS Community Builder (Serverless) + football. Bundesliga Match Facts powered by AWS is a
   well-known real-time ML system – how far can a fully serverless design get?
2. The honest gap to the real thing:
   - Real system: optical tracking data (> 3.6 million events per match), Amazon MSK, one stateful Fargate
     container per statistic and game, SageMaker models; Lambda only at the edges.
   - This project: open event data (~3,400 events per match, Hudl StatsBomb), Kinesis, Lambda, DynamoDB,
     AppSync Events. It proves the pattern, not the scale.
3. The plan: 7 phases, each with a demo (see docs/plan.md). Default replay: Leverkusen 3-0 FC Bayern
   (February 2024).
4. Guardrails first: two stacks (always-on core vs per-session stream), budget alerts with credits
   excluded, the stack watchdog, one cost allocation tag. See ADR 0001.
5. Tooling: CDK v2 in Python, Powertools for AWS Lambda, pytest with CDK assertions and moto, GitHub
   Actions running lint, tests and synth on every PR.

## Numbers to collect

- [x] CoreStack: 11 resources (10 plus CDK metadata), deployed in 111.6 s on 2026-12-17 ([make-core-up.png](make-core-up.png))
- [ ] Idle cost of CoreStack after one week (Cost Explorer, tag `project=matchday`)
- [x] CI run duration: 1m 29s total, test-and-synth job 1m 5s (first run, 2026-12-17)
- [x] Test count: 24 tests (Phase 0)

## Screenshots to collect

- [x] `make diff` output for CoreStack: [make-diff.png](make-diff.png)
- [x] CloudFormation console with CDKToolkit and CoreStack: [cloudformation_stack.png](cloudformation_stack.png)
- [x] Budget `matchday-monthly` with the two alerts: [budgets.png](budgets.png)
- [ ] Budget alert email (address hidden)
- [x] Watchdog test email: [alert-email.png](alert-email.png)
- [x] Green GitHub Actions run: [successful-ci.png](successful-ci.png)

## Lessons learned (fill in while working)

- Credits hide spend: a budget that includes credits never alerts while they last.
- `CfnBudget` is not reached by `Tags.of(app)`; tag it explicitly via `resource_tags`.
- CDK CLI 2.1151 no longer accepts `--all` on `cdk synth`; synth and diff cover all stacks by default.
- `cdk bootstrap` run inside the project folder still synthesizes the app first, so it needs the venv
  and all required context (`budgetEmail`). Hence `make bootstrap` instead of a raw `npx` command.
- Without `AWS_PROFILE` set, the CLI silently falls back to the `default` profile. The first bootstrap
  landed in the wrong account and had to be cleaned up (stack, then the retained S3 bucket). The make
  targets that call AWS now refuse to run without `AWS_PROFILE` and print the target account first.
