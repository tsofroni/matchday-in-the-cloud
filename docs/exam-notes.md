# Exam notes

Two exam-style "why" questions per session about the decisions just made. Raw material for posts and
SAA-C03-style revision.

## Phase 0 – Setup and guardrails (2026-12-17)

**Q1. The project needs a Kinesis data stream that is used only a few hours a week. Which option keeps the
idle cost lowest while keeping the rest of the infrastructure always available?**

- A. Kinesis on-demand mode in the main stack
- B. One provisioned shard in the main stack
- C. One provisioned shard in a separate stack that is deployed per session and deleted afterwards
- D. Replace Kinesis with an always-on Amazon MSK cluster

<details><summary>Answer</summary>

**C.** Kinesis bills per shard-hour (provisioned) or per stream-hour (on-demand) even with no traffic. On-demand
idles at about $29/month, one provisioned shard at about $11/month. Putting the stream in its own stack and
deleting it after each session reduces the idle cost to zero. MSK is billed per broker-hour and costs far more.
</details>

**Q2. An account has $150 in promotional credits. An AWS Budgets cost budget with an actual-spend alert at
$15 never sends an email, although the services used would cost more than $15 a month. What is the most
likely cause, and how is it fixed?**

<details><summary>Answer</summary>

The budget includes credits in its cost types, so the net spend stays at $0 while the credits last. Set the
budget's cost types to exclude credits (and refunds) (`IncludeCredit: false`) so it tracks gross usage.
Budgets without actions are free, and a FORECASTED alert gives an early warning before the actual threshold.
</details>
