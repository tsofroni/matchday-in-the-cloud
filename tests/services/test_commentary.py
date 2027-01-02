"""Goal commentary: one clean sentence, stored once, published live, never failing a goal."""

import json
from types import SimpleNamespace

import anthropic
import httpx2
import pytest

from services.commentary import handler
from services.commentary.handler import (
    BedrockWriter,
    CommentaryError,
    CommentaryStore,
    clean,
    comment_on,
    facts_for,
    parse_goal,
)
from services.processor.state import event_sk, from_dynamo, match_pk, to_dynamo
from tests.services.test_processor import TABLE

GOAL_EVENT = {
    "source": "matchday.processor",
    "detail-type": "MatchGoal",
    "detail": {
        "matchId": "3895232",
        "eventId": "57cf2298-1d5f-4ddc-b495-a7c5a1293725",
        "seq": 4156,
        "matchClock": "94:38",
        "team": "Bayer Leverkusen",
        "side": "home",
        "player": "Jeremie Frimpong",
        "ownGoal": False,
        "homeTeam": "Bayer Leverkusen",
        "awayTeam": "Bayern Munich",
        "score": {"home": 3, "away": 0},
        "xg": 0.0029,
    },
}


class FakeWriter:
    model = "eu.anthropic.claude-haiku-5-5"

    def __init__(self, text="Frimpong seals it in stoppage time: 3-0 Leverkusen.", fail=False):
        self.text = text
        self.fail = fail
        self.calls = []

    def write(self, facts):
        self.calls.append(facts)
        if self.fail:
            raise CommentaryError("the model declined")
        return clean(self.text)


class FakeLive:
    enabled = True

    def __init__(self, fail=False):
        self.messages = []
        self.fail = fail

    def publish(self, channel, message):
        if self.fail:
            raise RuntimeError("AppSync unavailable")
        self.messages.append((channel, message))
        return True


@pytest.fixture
def store(aws):
    _, dynamodb = aws
    detail = GOAL_EVENT["detail"]
    dynamodb.put_item(
        TableName=TABLE,
        Item=to_dynamo(
            {
                "pk": match_pk(detail["matchId"]),
                "sk": event_sk(detail["seq"], detail["eventId"]),
                "eventId": detail["eventId"],
                "isGoal": True,
            }
        ),
    )
    return CommentaryStore(dynamodb, TABLE)


def stored_item(store):
    goal = parse_goal(GOAL_EVENT)
    return from_dynamo(
        store.client.get_item(TableName=TABLE, Key=store._key(goal))["Item"]  # noqa: SLF001
    )


def test_facts_are_only_what_the_event_says():
    facts = facts_for(parse_goal(GOAL_EVENT))
    assert facts.splitlines() == [
        "Minute: 94'",
        "Scoring team: Bayer Leverkusen",
        "Scorer: Jeremie Frimpong",
        "Score after the goal: Bayer Leverkusen 3-0 Bayern Munich",
        "Expected goals (xG) of the shot: 0.00",
    ]


def test_own_goal_has_no_xg_line():
    event = json.loads(json.dumps(GOAL_EVENT))
    event["detail"].update({"ownGoal": True, "xg": None})
    facts = facts_for(parse_goal(event))
    assert "(own goal)" in facts and "xG" not in facts


def test_incomplete_detail_is_refused():
    with pytest.raises(ValueError):
        parse_goal({"detail": {"matchId": "1"}})


def test_clean_makes_one_short_line():
    assert clean('  "Goal!\n  What a finish."  ') == "Goal! What a finish."
    long = clean("word " * 80)
    assert len(long) <= 200 and long.endswith("…")
    with pytest.raises(CommentaryError):
        clean("  \n ")


def test_comment_is_stored_and_published(store):
    writer, live = FakeWriter(), FakeLive()
    result = comment_on(parse_goal(GOAL_EVENT), store=store, writer=writer, live=live)
    assert result["status"] == "published"
    item = stored_item(store)
    assert item["commentary"] == "Frimpong seals it in stoppage time: 3-0 Leverkusen."
    assert item["commentaryModel"] == "eu.anthropic.claude-haiku-5-5"
    channel, message = live.messages[0]
    assert channel == "/matches/3895232"
    assert message["type"] == "commentary"
    assert message["eventId"] == GOAL_EVENT["detail"]["eventId"]


def test_a_second_delivery_does_not_call_the_model(store):
    goal = parse_goal(GOAL_EVENT)
    comment_on(goal, store=store, writer=FakeWriter(), live=FakeLive())
    again = FakeWriter(text="Something else entirely.")
    result = comment_on(goal, store=store, writer=again, live=FakeLive())
    assert result == {"status": "exists"}
    assert again.calls == []
    assert stored_item(store)["commentary"].startswith("Frimpong")


def test_a_race_keeps_the_first_commentary(store):
    goal = parse_goal(GOAL_EVENT)
    assert store.save(goal, "First.", "m") is True
    assert store.save(goal, "Second.", "m") is False
    assert stored_item(store)["commentary"] == "First."


def test_unknown_goal_item_is_skipped(aws):
    _, dynamodb = aws
    writer = FakeWriter()
    result = comment_on(
        parse_goal(GOAL_EVENT),
        store=CommentaryStore(dynamodb, TABLE),
        writer=writer,
        live=FakeLive(),
    )
    assert result == {"status": "no-goal-item"}
    assert writer.calls == []


def test_live_failure_still_stores_it(store):
    result = comment_on(
        parse_goal(GOAL_EVENT), store=store, writer=FakeWriter(), live=FakeLive(fail=True)
    )
    assert result["status"] == "stored"
    assert stored_item(store)["commentary"]


def test_handler_never_raises_and_counts_failures(store, monkeypatch, capsys):
    monkeypatch.setattr(handler, "_deps", (store, FakeWriter(fail=True), FakeLive()))
    result = handler.lambda_handler(GOAL_EVENT, _context())
    assert result["status"] == "failed" and "CommentaryError" in result["error"]
    emf = [json.loads(line) for line in capsys.readouterr().out.splitlines() if '"_aws"' in line]
    assert emf[0]["CommentaryFailed"] == [1.0]
    assert "commentary" not in stored_item(store)


def test_handler_counts_a_written_commentary(store, monkeypatch, capsys):
    monkeypatch.setattr(handler, "_deps", (store, FakeWriter(), FakeLive()))
    assert handler.lambda_handler(GOAL_EVENT, _context())["status"] == "published"
    emf = [json.loads(line) for line in capsys.readouterr().out.splitlines() if '"_aws"' in line]
    assert emf[0]["CommentaryWritten"] == [1.0]


def _context():
    return SimpleNamespace(
        function_name="matchday-commentary",
        memory_limit_in_mb=256,
        invoked_function_arn="arn:aws:lambda:eu-central-1:123456789012:function:matchday-commentary",
        aws_request_id="req",
    )


# --- the Bedrock writer, with a stand-in for the SDK client ---


class FakeMessages:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.kwargs = None

    def create(self, **kwargs):
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return self.response


def message(text, stop_reason="end_turn"):
    blocks = [
        SimpleNamespace(type="thinking", thinking=""),
        SimpleNamespace(type="text", text=text),
    ]
    return SimpleNamespace(content=blocks, stop_reason=stop_reason)


def writer_with(messages):
    return BedrockWriter(
        "eu.anthropic.claude-haiku-5-5", "eu-central-1", client=SimpleNamespace(messages=messages)
    )


def test_writer_asks_for_one_sentence_at_low_effort():
    messages = FakeMessages(response=message("Frimpong makes it three.\n"))
    assert writer_with(messages).write("facts") == "Frimpong makes it three."
    kwargs = messages.kwargs
    assert kwargs["model"] == "eu.anthropic.claude-haiku-5-5"
    assert kwargs["output_config"] == {"effort": "low"}
    assert "one sentence" in kwargs["system"]
    assert kwargs["messages"] == [{"role": "user", "content": "facts"}]


def test_writer_treats_a_refusal_as_no_commentary():
    with pytest.raises(CommentaryError, match="declined"):
        writer_with(FakeMessages(response=message("", stop_reason="refusal"))).write("facts")


def test_writer_turns_api_errors_into_commentary_errors():
    request = httpx2.Request(
        "POST", "https://bedrock-runtime.eu-central-1.amazonaws.com/model/x/invoke"
    )
    error = anthropic.APIConnectionError(request=request)
    with pytest.raises(CommentaryError, match="connection"):
        writer_with(FakeMessages(error=error)).write("facts")


def test_writer_keeps_bedrocks_reason_for_api_errors():
    request = httpx2.Request(
        "POST", "https://bedrock-runtime.eu-central-1.amazonaws.com/model/x/invoke"
    )
    response = httpx2.Response(404, request=request, json={"message": "model not found"})
    error = anthropic.NotFoundError("model not found", response=response, body=None)
    with pytest.raises(CommentaryError, match="API error 404: model not found"):
        writer_with(FakeMessages(error=error)).write("facts")
