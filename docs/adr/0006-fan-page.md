# ADR 0006: The live fan page

- **Status:** accepted
- **Date:** 2027-01-01
- **Phase:** 5
- **Builds on:** ADR 0003 (stacks find each other by fixed names), ADR 0004 (match state in DynamoDB,
  written idempotently), ADR 0005 (xG per shot)

## Context

Phase 5 puts the match on a public web page. Phase 5 is done when:

- two browsers watch the same replay live;
- a browser that joins at minute 60 shows the correct state;
- the p95 end-to-end latency is measured and published in the README.

Constraints:

- **Public means abuse is possible.** Anyone can open the page, reload it in a loop, or take the
  credentials the page uses. Nothing may bill per hour, and an attack must not turn into a bill.
- **The account allows 10 concurrent Lambda executions in total** (checked with
  `aws lambda get-account-settings`). AWS requires leaving the account's unreserved concurrency
  untouched below that quota, so the plan's reserved concurrency of 5 per public Lambda can't be set.
- **CloudFront's flat-rate Free plan** costs $0 and includes AWS WAF with an IP rate-limit rule, with
  no overage charges. It has rules of its own:
  - you join it in the console; there is no CloudFormation property for it;
  - custom cache policies and response-header policies are not allowed (managed ones are);
  - origin access control is allowed, the older origin access identity is not;
  - a subscribed distribution can only be deleted after cancelling the plan, once the billing cycle
    ends.

## Decision

1. **AppSync Events for the push channel.** One channel per match, `/matches/{matchId}`, in the
   namespace `matches`. It has no idle cost, manages the WebSockets itself, and fans out one publish to
   every subscriber.
   - The processor publishes **one message per match and batch**: the STATE item after the batch plus the
     batch's key events. That's about 100 messages per match at 10x.
   - It is an HTTP POST signed with SigV4 using the processor's role (`services/processor/live.py`).
2. **Two auth modes, each with one job.**
   - Browsers subscribe with an **API key**. It is public by design, since every browser needs it.
   - Only **IAM** can publish: the namespace accepts no API key for publishing, and only the processor's
     role holds `appsync:EventPublish`, scoped to the namespace.
   - The key expires 7 days after each deploy of CoreStack (`make core-up` renews it). So a leaked key
     is useless within a week, and the diff shows a new expiry on every deploy.
   - The page gets the key from the catch-up response, so no key is ever baked into the web files.
3. **At-most-once live messages, healed by catch-up.**
   - A failed publish does not fail the batch. Retrying the stream for a cosmetic message would delay
     the state for everyone. It is logged, and the metric `PublishFailed` counts it.
   - DynamoDB stays the truth. Every message carries the full state, so the next message corrects the
     score.
   - Every state carries `keyEvents`, the number of stored key events. If the page holds fewer, it
     knows it missed one and fetches the catch-up endpoint.
   - The same merge rules cover everything: events by `eventId`, state by `lastSeq`. So duplicates, a
     replayed batch and a reconnect are all harmless.
4. **Catch-up: a Lambda function URL behind CloudFront.**
   - `GET /api/matches/{matchId}` returns the state, every key event so far in match order, and where
     to subscribe. It uses the same shapes as the live messages (`services/common/live_event.py`).
   - The function URL uses `AWS_IAM` auth with a Lambda origin access control, so only this
     distribution can call it. There is no public invoke permission.
   - The Lambda answers with `Cache-Control: max-age=2`, so a crowd arriving at once reaches the
     Lambda about once per edge location every 2 seconds. This, together with the WAF rate limit,
     replaces reserved concurrency.
   - The path carries the match ID, with no query string, because the managed `CachingOptimized`
     policy keys on the path alone.
   - The page subscribes first and fetches catch-up again after `subscribe_success`, so no update falls
     into the gap between the two.
5. **A third stack, FanStack**, holding only the site bucket and the distribution.
   - The distribution is tied to things CloudFormation doesn't manage: the Free plan and the web ACL the
     plan attaches.
   - Deploys of CoreStack never touch it.
   - After joining the plan, `make fan-up FAN_WEB_ACL=<arn>` passes the web ACL's ARN as context, so a
     redeploy keeps the association instead of removing it.
   - FanStack reads the function URL's domain from an SSM parameter at deploy time. There is no
     cross-stack reference, the same pattern as ADR 0004.
6. **A static page with no build step** (`web/`: HTML, CSS and about 450 lines of JavaScript).
   - `make web-up` uploads it with boto3 and invalidates `/*`. There is no BucketDeployment, which would
     add a custom-resource Lambda with broad S3 permissions.
   - `?demo=1` plays `web/demo.json`, the messages the real processor produced for the test fixture, so
     the page can be built and checked without AWS.
7. **Latency measured in two places.**
   - `EmitToPublishMs` (CloudWatch, per batch) runs from the earliest `emittedAt` in the batch to the
     moment the message is sent. It is the number in the README (`make latency`).
   - The page shows "pitch → this screen" from the newest event's `emittedAt`. It is labelled as
     approximate because it compares the browser's clock with AWS's.

## Alternatives considered

- **API Gateway WebSocket API.** You keep the connection IDs yourself (a DynamoDB table plus a Lambda
  on connect and disconnect) and send to each connection one by one. That's more code and more
  invocations per message, for the same result.
- **AWS IoT Core over MQTT.** Also no idle cost, but browsers need SigV4 credentials, typically from a
  Cognito identity pool. That's another service, for a page that only reads.
- **Polling the catch-up endpoint every second.** It's simple, but latency is at least the poll
  interval, and every viewer costs a request per second, which is the pattern the WAF rule exists to
  stop.
- **Everything in CoreStack.** It keeps two stacks, but every `core-up` would update the distribution
  and could drop the web ACL the console attached.
- **Pay-as-you-go CloudFront without WAF.** It avoids the console step, but nothing limits a client
  that loops. The flat-rate plan includes WAF, where pay-as-you-go bills it per month.
- **Publishing only new key events.** Smaller messages, but one lost message would leave the score
  wrong until the next goal. The full state in every message costs about 300 bytes more.

## Consequences

- **Nothing new bills per hour.** AppSync Events bills per operation and connection minute, a fraction
  of a cent per replay at this scale. CloudFront, WAF and the catch-up Lambda cost $0 on the Free plan.
- **The API key is public.** Someone could subscribe from a script and hold connections open. That
  costs connection minutes, capped by the key's expiry, and the $5 budget alert stays on. If that ever
  happens, the fix is to delete the key (`make core-up` creates a new one) or to move to a Lambda
  authorizer.
- **FanStack outlives the project by up to a month.** To delete it, cancel the plan first and wait for
  the billing cycle to end (setup guide, end of project).
- **A reset mid-session shows on open pages.** `make reset-state` followed by a new replay sends a
  state with fewer key events and a lower `lastSeq`, and the page starts over from it.
- **No reserved concurrency.** Until the quota is raised, a burst on the catch-up Lambda could take
  concurrency the processor needs. The 2-second cache and the WAF rate limit make that unlikely; a
  quota increase (free, in Service Quotas) would allow it later.
