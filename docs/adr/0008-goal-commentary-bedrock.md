# ADR 0008: One-line goal commentary with Claude on Amazon Bedrock

- **Status:** accepted
- **Date:** 2027-01-02
- **Phase:** 6
- **Builds on:** ADR 0004 (MatchGoal event, idempotent writes keyed on eventId), ADR 0006 (live
  channel, catch-up, IAM-only publishing)

## Context

The plan's optional Phase 6 item: one Amazon Bedrock call that writes a one-line commentary for each
goal. It must not put anything that already works at risk:

- the goal email comes from the MatchGoal rule and must not wait for a model;
- the live page must show the goal whether or not the model answers;
- EventBridge delivers at least once, and the processor may announce a goal twice (ADR 0004);
- a model may invent facts (an assist, a header, a crowd) that the data does not have;
- the page is public, so whatever the model writes is shown to strangers.

## Decision

### Trigger and flow

A third target on the existing MatchGoal rule: the Lambda `matchday-commentary` (CoreStack, 1024 MB,
60 s, free while idle). EventBridge retries it twice within 10 minutes. For each goal it:

1. **Reads the goal item** (consistent read). If it already has `commentary`, it stops.
2. **Asks the model** for one sentence built only from the facts in the event: minute, scoring team,
   scorer (marked *own goal* when it is one), the score after the goal and, when present, the xG of the
   shot. Nothing else goes into the prompt.
3. **Stores it** with `attribute_exists(pk) AND attribute_not_exists(commentary)`. If two deliveries
   race, one wins and the other stops; the text never changes once stored.
4. **Publishes** `{type: "commentary", matchId, eventId, text}` to `/matches/{matchId}` with the IAM
   publish grant. Catch-up returns the stored text as part of the goal event, so a late joiner sees it.

The goal email is unchanged: it still comes straight from the rule, so Phase 3's "goal to email"
timing holds. The commentary appears on the page only.

### Model and SDK

- **Claude Haiku 5.5** (`anthropic.claude-haiku-5-5`), the smallest current Claude model, enough for one
  sentence. A CDK context value (`commentaryModel`) can change it.
- The official **Anthropic Python SDK** (`anthropic[bedrock]`) through its Bedrock client, on the
  `bedrock-mantle` endpoint in eu-central-1, signed with the function's role.
- Thinking is adaptive by default on this model; the call asks for `effort: low`, caps `max_tokens`
  at 1,024 and treats `stop_reason: "refusal"` as a failure.
- The SDK ships in the function's **own layer**, built by `make layers` with pip's cross-platform
  wheels for Linux arm64 and Python 3.13 (no Docker). It also pins Powertools; the shared Powertools
  layer is not attached, so the two can't bring different pydantic versions. boto3 and botocore are
  pruned (the runtime has them). About 26 MB unzipped.

### Keeping the output safe to show

- The system prompt: exactly one sentence, at most 25 words, English, **only the facts given**, no
  hashtags, emojis or quotes.
- The code collapses whitespace, strips quotes and cuts at 200 characters. An empty answer is a failure.
- The page labels the line **AI commentary** and writes it with `textContent`, never as HTML.
- The input is our own event data, not user text, so there is no prompt-injection path from visitors.

### Failure policy

Any failure (throttling, a timeout, no model access, a refusal, an empty answer) is logged as a
warning, counted as `CommentaryFailed`, and **not raised**. The goal row simply has no commentary. The
SDK retries once, with 20 s per attempt, so the function never outlasts its 60 s timeout. Success is
counted as `CommentaryWritten`.

### Permissions

- `bedrock-mantle:CreateInference` on `arn:aws:bedrock-mantle:eu-central-1:<account>:project/*`, with the
  condition `bedrock-mantle:Model = anthropic.claude-haiku-5-5`. No other model can be called with
  this role.
- `dynamodb:GetItem` and `dynamodb:UpdateItem` on the match-state table.
- `appsync:EventPublish` on the live namespace (the same grant as the processor).

### Cost

A goal costs about 150 input tokens plus the system prompt, and up to a few hundred output tokens
including thinking. At about $0.11 per million input and $0.55 per million output tokens (regional
endpoint, third-party listings in January 2027; check the Bedrock pricing page), three goals cost
**well under a tenth of a cent**. The Lambda and DynamoDB share is smaller still.

## Consequences

- **Lesson from the first run (2027-01-02): CPU, not the model, was the limit.** At 256 MB the function
  timed out after 30 s without a single log line. Importing the Anthropic SDK takes about 5 s on a full
  desktop core, and 256 MB gives a Lambda roughly a seventh of a vCPU; the import ran inside the first
  request, where the SDK's own timeout doesn't apply. Fix: the import moved to module load (the init
  phase), memory went to 1024 MB (about four times the CPU) and the timeout to 60 s. The extra memory
  costs about $0.0001 per goal.
- **Where the request runs.** In eu-central-1, Bedrock offers Claude Haiku 5.5 only through the `eu.`
  and `global.` inference profiles (`aws bedrock list-foundation-models`), and Anthropic's Bedrock page
  lists Frankfurt with the endpoint types *Global, EU*, not *In-region only*. So a request from
  Frankfurt is served somewhere in the EU or, on the global route, anywhere, not necessarily in
  Frankfurt itself. For public match facts that is acceptable. The page doesn't say how the regional
  Mantle hostname treats the plain model ID in such a region; `make commentary-check` answers it: a
  `400`/`404` naming the model would mean switching the model ID or route.
- **One console step:** Bedrock model access for Claude Haiku 5.5 (the Anthropic first-use form).
  Without it every call fails with `CommentaryFailed` and the page shows goals without commentary.
  `make commentary-check` tests layer, permission and model access against a stored goal, before a
  billed session.
- The text is written once per goal and stays. A second replay of the same match shows the same
  commentary unless the state is reset.
- `make synth` and every deploy now build the layer first (skipped when `requirements-commentary.txt`
  is unchanged). CI does the same.

## Alternatives considered

- **boto3 `bedrock-runtime` Converse.** Works without a layer, but the project uses the official SDK for
  Claude calls, with typed errors and the current request surface.
- **Commentary in the email.** The email would have to wait for the model, or a second email would
  follow. Rejected: the email path stays model-free.
- **Calling the model from the processor.** Would put a network call with seconds of latency into
  the stream path and make processing depend on Bedrock. Rejected.
- **A bigger model.** One factual sentence needs no more; Haiku keeps the cost negligible.
