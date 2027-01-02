"""Goal commentary: one sentence per goal, written by Claude Haiku on Amazon Bedrock.

The MatchGoal rule (CoreStack) invokes this function next to the log group and the email. For
each goal it:

1. reads the goal's event item; if it already has a commentary, it stops (EventBridge delivers
   at least once, and the processor may announce a goal twice, ADR 0004),
2. asks the model for one sentence built only from the facts in the event,
3. stores it on the event item, only if no commentary is there yet,
4. publishes {"type": "commentary", ...} to /matches/{matchId}; the fan page shows it under the
   goal, labelled as AI commentary. Catch-up returns it too (services/common/live_event.py).

A failure anywhere is logged and counted (CommentaryFailed) and never raised: the goal, its
email and the live page do not depend on the model (ADR 0008).

The model is called through the official Anthropic SDK's Bedrock client (bedrock-runtime
InvokeModel, SigV4 with the function's role), by the EU inference profile: in eu-central-1,
Claude Haiku 5.5 is not served in-region, and it isn't on the bedrock-mantle endpoint there.
The SDK and a pinned Powertools come from the
function's own Lambda layer, built by `make layers` (the shared Powertools layer is not attached,
so the two can't disagree on pydantic).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

# The SDK is imported here, at init, not inside the first request: the import takes seconds of
# CPU, and a request-time import at 256 MB used up the whole 30 s timeout (Phase 6 fix).
import anthropic
import boto3
from anthropic import AnthropicBedrock
from aws_lambda_powertools import Logger, Metrics
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext
from botocore.exceptions import ClientError

from services.common.live_event import channel_for
from services.processor.live import LivePublisher
from services.processor.state import event_sk, from_dynamo, match_pk, to_dynamo

logger = Logger()
metrics = Metrics()

DEFAULT_MODEL = "eu.anthropic.claude-haiku-5-5"
MAX_CHARS = 200
# Thinking counts against max_tokens; at low effort a one-liner needs a few hundred at most.
MAX_TOKENS = 1024

SYSTEM_PROMPT = (
    "You write live commentary for a football fan page. You get the facts of one goal. "
    "Reply with exactly one sentence of at most 25 words, in English. "
    "Use only the facts given: do not invent assists, tactics, crowd reactions, earlier events "
    "or anything else that is not in the facts. No hashtags, no emojis, no quotation marks."
)


class CommentaryError(RuntimeError):
    """The model gave no usable sentence."""


class Writer(Protocol):
    model: str

    def write(self, facts: str) -> str: ...


@dataclass(frozen=True)
class Goal:
    match_id: str
    event_id: str
    seq: int
    minute: str
    team: str
    player: str | None
    own_goal: bool
    home_team: str
    away_team: str
    home_goals: int
    away_goals: int
    xg: float | None


def parse_goal(event: Any) -> Goal:
    detail = event.get("detail") if isinstance(event, dict) else None
    if not isinstance(detail, dict):
        raise ValueError("event has no MatchGoal detail")
    score = detail.get("score") or {}
    try:
        return Goal(
            match_id=str(detail["matchId"]),
            event_id=str(detail["eventId"]),
            seq=int(detail["seq"]),
            minute=str(detail["matchClock"]).split(":")[0].lstrip("0") or "0",
            team=str(detail["team"]),
            player=detail.get("player"),
            own_goal=bool(detail.get("ownGoal")),
            home_team=str(detail["homeTeam"]),
            away_team=str(detail["awayTeam"]),
            home_goals=int(score["home"]),
            away_goals=int(score["away"]),
            xg=float(detail["xg"]) if detail.get("xg") is not None else None,
        )
    except (KeyError, TypeError, ValueError) as error:
        raise ValueError(f"incomplete MatchGoal detail: {error}") from error


def facts_for(goal: Goal) -> str:
    """The only input the model sees: the facts, one per line."""
    lines = [
        f"Minute: {goal.minute}'",
        f"Scoring team: {goal.team}",
        f"Scorer: {goal.player or 'unknown'}" + (" (own goal)" if goal.own_goal else ""),
        f"Score after the goal: {goal.home_team} {goal.home_goals}-{goal.away_goals} "
        f"{goal.away_team}",
    ]
    if goal.xg is not None:
        lines.append(f"Expected goals (xG) of the shot: {goal.xg:.2f}")
    return "\n".join(lines)


def clean(text: str) -> str:
    """One line, no surrounding quotes, at most 200 characters (cut at a word)."""
    line = re.sub(r"\s+", " ", text).strip().strip("\"'“”‘’").strip()
    if len(line) > MAX_CHARS:
        line = line[: MAX_CHARS - 1].rsplit(" ", 1)[0].rstrip(",;:-") + "…"
    if not line:
        raise CommentaryError("empty commentary")
    return line


class BedrockWriter:
    """Claude Haiku on Amazon Bedrock through the Anthropic SDK's Bedrock client."""

    def __init__(self, model: str, region: str, client=None):
        self.model = model
        if client is None:
            # Two attempts of at most 20 s each stay inside the 60 s function timeout.
            client = AnthropicBedrock(aws_region=region, timeout=20.0, max_retries=1)
        self._client = client

    def write(self, facts: str) -> str:
        logger.info("Asking the model", extra={"model": self.model})
        try:
            message = self._client.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                output_config={"effort": "low"},
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": facts}],
            )
        except anthropic.RateLimitError as error:
            raise CommentaryError("rate limited") from error
        except anthropic.APIStatusError as error:
            # Bedrock's message says what is wrong (model ID, access, parameters); no secrets.
            raise CommentaryError(
                f"API error {error.status_code}: {error.message[:200]}"
            ) from error
        except anthropic.APIConnectionError as error:
            raise CommentaryError("no connection to Bedrock") from error
        if message.stop_reason == "refusal":
            raise CommentaryError("the model declined")
        text = " ".join(block.text for block in message.content if block.type == "text")
        return clean(text)


class CommentaryStore:
    def __init__(self, client, table_name: str):
        self.client = client
        self.table_name = table_name

    def _key(self, goal: Goal) -> dict[str, Any]:
        return to_dynamo({"pk": match_pk(goal.match_id), "sk": event_sk(goal.seq, goal.event_id)})

    def existing(self, goal: Goal) -> dict[str, Any] | None:
        item = self.client.get_item(
            TableName=self.table_name, Key=self._key(goal), ConsistentRead=True
        ).get("Item")
        return from_dynamo(item) if item else None

    def save(self, goal: Goal, text: str, model: str) -> bool:
        """False if another invocation stored a commentary first."""
        try:
            self.client.update_item(
                TableName=self.table_name,
                Key=self._key(goal),
                UpdateExpression="SET commentary = :text, commentaryModel = :model",
                ConditionExpression="attribute_exists(pk) AND attribute_not_exists(commentary)",
                ExpressionAttributeValues=to_dynamo({":text": text, ":model": model}),
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def comment_on(
    goal: Goal, *, store: CommentaryStore, writer: Writer, live: LivePublisher
) -> dict[str, Any]:
    item = store.existing(goal)
    if item is None:
        return {"status": "no-goal-item"}
    if item.get("commentary"):
        return {"status": "exists"}
    text = writer.write(facts_for(goal))
    if not store.save(goal, text, writer.model):
        return {"status": "exists"}
    message = {
        "type": "commentary",
        "matchId": goal.match_id,
        "eventId": goal.event_id,
        "text": text,
        "publishedAt": utc_now_iso(),
    }
    try:
        live.publish(channel_for(goal.match_id), message)
    except Exception:  # stored anyway: catch-up delivers it to the page
        logger.exception("Commentary not published live", extra={"eventId": goal.event_id})
        return {"status": "stored", "text": text}
    return {"status": "published", "text": text}


_deps: tuple[CommentaryStore, Writer, LivePublisher] | None = None


def dependencies() -> tuple[CommentaryStore, Writer, LivePublisher]:
    global _deps
    if _deps is None:
        _deps = (
            CommentaryStore(boto3.client("dynamodb"), os.environ["TABLE_NAME"]),
            BedrockWriter(
                os.environ.get("COMMENTARY_MODEL", DEFAULT_MODEL), os.environ["AWS_REGION"]
            ),
            LivePublisher(os.environ.get("EVENTS_HTTP_DOMAIN")),
        )
    return _deps


@logger.inject_lambda_context
@metrics.log_metrics
def lambda_handler(event: dict, context: LambdaContext) -> dict:
    try:
        goal = parse_goal(event)
        store, writer, live = dependencies()
        result = comment_on(goal, store=store, writer=writer, live=live)
    except Exception as error:  # never fail the goal: log, count, move on (ADR 0008)
        logger.warning("No commentary", extra={"error": repr(error)})
        metrics.add_metric(name="CommentaryFailed", unit=MetricUnit.Count, value=1)
        # The reason goes back to the caller too (make commentary-check); it holds no secrets.
        return {"status": "failed", "error": repr(error)[:300]}
    if result["status"] in ("published", "stored"):
        metrics.add_metric(name="CommentaryWritten", unit=MetricUnit.Count, value=1)
    logger.info("Commentary", extra={"eventId": goal.event_id, **result})
    return result
