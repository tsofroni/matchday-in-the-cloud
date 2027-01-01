"""Match state in one DynamoDB table, written so that a replayed event changes nothing.

Items per match (pk = MATCH#<matchId>):
- sk = STATE: the score sheet. Counters per side (goals, shots, shots on target, cards, xG), status,
  period, match clock and the seq of the last event the clock was moved to.
- sk = EVENT#<seq:06d>#<eventId>: one item per key event (47 in the demo match). Sorted by seq, so
  "the last 20 events" is a descending query, and the item doubles as the idempotency marker.

Exactly-once state: a key event is applied in one TransactWriteItems with two actions, a Put of
its event item under the condition that the item does not exist yet, and an Update of the
counters. If the condition fails, the whole transaction is cancelled, so a duplicate (a retried
batch, or the same match replayed twice) changes neither item.

Passes, carries and the other ~4,000 events are not written one by one. Once per batch, the
clock moves to the batch's highest seq, under the condition that it only moves forward.

At-least-once goals: after a goal's transaction the processor puts a MatchGoal event on
EventBridge and then sets goalPublished on the event item. If it fails in between, the retry
finds the duplicate without the flag and sends the goal again. Consumers dedupe by eventId.
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError

STATE_SK = "STATE"
EVENT_PREFIX = "EVENT#"
SIDES = ("home", "away")
RED_CARDS = frozenset({"Red Card", "Second Yellow"})

_serializer = TypeSerializer()
_deserializer = TypeDeserializer()


def match_pk(match_id: str) -> str:
    return f"MATCH#{match_id}"


def event_sk(seq: int, event_id: str) -> str:
    return f"{EVENT_PREFIX}{seq:06d}#{event_id}"


def to_dynamo(value: dict[str, Any]) -> dict[str, Any]:
    """Python dict -> DynamoDB attribute map. Floats become Decimal (DynamoDB has no float)."""
    plain = json.loads(json.dumps(value), parse_float=Decimal)
    return {key: _serializer.serialize(item) for key, item in plain.items() if item is not None}


def from_dynamo(item: dict[str, Any]) -> dict[str, Any]:
    return {key: _plain(_deserializer.deserialize(value)) for key, value in item.items()}


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return value


def counter_increments(enriched: dict[str, Any]) -> dict[str, int | float]:
    """State counters this key event adds to, e.g. {"homeShots": 1, "homeXg": 0.1591}."""
    side = enriched["side"]
    increments: dict[str, int | float] = {"keyEvents": 1}
    if enriched["type"] == "Shot" and enriched["period"] < 5:
        increments[f"{side}Shots"] = 1
        if enriched.get("onTarget"):
            increments[f"{side}ShotsOnTarget"] = 1
        if enriched.get("xg") is not None:
            increments[f"{side}Xg"] = enriched["xg"]
    if enriched["isGoal"]:
        increments[f"{enriched['scoringSide']}Goals"] = 1
    card = enriched["details"].get("card")
    if card:
        increments[f"{side}{'Red' if card in RED_CARDS else 'Yellow'}Cards"] = 1
    return increments


def counter_names(enriched: dict[str, Any]) -> list[str]:
    """Names of the counters this key event adds to, e.g. ["keyEvents", "homeShots"]."""
    return list(counter_increments(enriched))


def status_after(enriched: dict[str, Any]) -> str | None:
    if enriched["type"] == "Half Start":
        return "Live"
    if enriched["type"] == "Half End":
        return "Half time" if enriched["period"] == 1 else "Full time"
    return None


class MatchStateStore:
    def __init__(self, client, table_name: str):
        self.client = client
        self.table = table_name

    def apply_key_event(self, enriched: dict[str, Any], header: dict[str, Any]) -> bool:
        """Store one key event and update the counters. False if it was already applied."""
        pk = match_pk(enriched["matchId"])
        sets = ["matchId = :matchId", "homeTeam = :homeTeam", "awayTeam = :awayTeam"]
        values: dict[str, Any] = {
            ":matchId": enriched["matchId"],
            ":homeTeam": header["homeTeam"],
            ":awayTeam": header["awayTeam"],
        }
        increments = counter_increments(enriched)
        for index, amount in enumerate(increments.values()):
            values[f":add{index}"] = amount
        status = status_after(enriched)
        if status:
            sets.append("#status = :status")
            values[":status"] = status
        expression = (
            "SET "
            + ", ".join(sets)
            + " ADD "
            + ", ".join(f"{name} :add{index}" for index, name in enumerate(increments))
        )
        update: dict[str, Any] = {
            "TableName": self.table,
            "Key": to_dynamo({"pk": pk, "sk": STATE_SK}),
            "UpdateExpression": expression,
            "ExpressionAttributeValues": to_dynamo(values),
        }
        if status:
            update["ExpressionAttributeNames"] = {"#status": "status"}

        item = {"pk": pk, "sk": event_sk(enriched["seq"], enriched["eventId"]), **enriched}
        try:
            self.client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self.table,
                            "Item": to_dynamo(item),
                            "ConditionExpression": "attribute_not_exists(pk)",
                        }
                    },
                    {"Update": update},
                ]
            )
        except ClientError as error:
            if _is_duplicate(error):
                return False
            raise
        return True

    def advance_clock(self, match_id: str, seq: int, match_clock: str, period: int) -> bool:
        """Move the clock to this seq if it is ahead of the stored one. False if not."""
        try:
            self.client.update_item(
                TableName=self.table,
                Key=to_dynamo({"pk": match_pk(match_id), "sk": STATE_SK}),
                UpdateExpression="SET matchClock = :clock, lastSeq = :seq, #period = :period",
                ConditionExpression="attribute_not_exists(lastSeq) OR lastSeq < :seq",
                ExpressionAttributeNames={"#period": "period"},
                ExpressionAttributeValues=to_dynamo(
                    {":clock": match_clock, ":seq": seq, ":period": period}
                ),
            )
        except ClientError as error:
            if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def score_after(self, match_id: str, seq: int) -> dict[str, int]:
        """Goals per side up to and including seq, counted from the stored goal events.

        Deterministic: the same goal always reports the same score, even when it is sent again
        after later goals were already stored.
        """
        score = {side: 0 for side in SIDES}
        kwargs: dict[str, Any] = {
            "TableName": self.table,
            "KeyConditionExpression": "pk = :pk AND sk BETWEEN :low AND :high",
            "FilterExpression": "isGoal = :true",
            "ProjectionExpression": "scoringSide",
            "ExpressionAttributeValues": to_dynamo(
                {
                    ":pk": match_pk(match_id),
                    ":low": EVENT_PREFIX,
                    ":high": f"{EVENT_PREFIX}{seq:06d}#~",
                    ":true": True,
                }
            ),
            "ConsistentRead": True,
        }
        while True:
            page = self.client.query(**kwargs)
            for item in page["Items"]:
                score[from_dynamo(item)["scoringSide"]] += 1
            if "LastEvaluatedKey" not in page:
                return score
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def goal_published(self, match_id: str, seq: int, event_id: str) -> bool:
        response = self.client.get_item(
            TableName=self.table,
            Key=to_dynamo({"pk": match_pk(match_id), "sk": event_sk(seq, event_id)}),
            ProjectionExpression="goalPublished",
            ConsistentRead=True,
        )
        return bool(from_dynamo(response.get("Item", {})).get("goalPublished"))

    def mark_goal_published(self, match_id: str, seq: int, event_id: str) -> None:
        self.client.update_item(
            TableName=self.table,
            Key=to_dynamo({"pk": match_pk(match_id), "sk": event_sk(seq, event_id)}),
            UpdateExpression="SET goalPublished = :true",
            ExpressionAttributeValues=to_dynamo({":true": True}),
        )

    def read_state(self, match_id: str) -> dict[str, Any] | None:
        response = self.client.get_item(
            TableName=self.table,
            Key=to_dynamo({"pk": match_pk(match_id), "sk": STATE_SK}),
            ConsistentRead=True,
        )
        return from_dynamo(response["Item"]) if "Item" in response else None

    def last_events(self, match_id: str, limit: int = 20) -> list[dict[str, Any]]:
        response = self.client.query(
            TableName=self.table,
            KeyConditionExpression="pk = :pk AND begins_with(sk, :prefix)",
            ExpressionAttributeValues=to_dynamo(
                {":pk": match_pk(match_id), ":prefix": EVENT_PREFIX}
            ),
            ScanIndexForward=False,
            Limit=limit,
        )
        return [from_dynamo(item) for item in response["Items"]]

    def all_events(self, match_id: str) -> list[dict[str, Any]]:
        """Every key event of a match in match order (about 50 small items, one or two pages)."""
        kwargs: dict[str, Any] = {
            "TableName": self.table,
            "KeyConditionExpression": "pk = :pk AND begins_with(sk, :prefix)",
            "ExpressionAttributeValues": to_dynamo(
                {":pk": match_pk(match_id), ":prefix": EVENT_PREFIX}
            ),
        }
        events: list[dict[str, Any]] = []
        while True:
            page = self.client.query(**kwargs)
            events.extend(from_dynamo(item) for item in page["Items"])
            if "LastEvaluatedKey" not in page:
                return events
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def _is_duplicate(error: ClientError) -> bool:
    if error.response["Error"]["Code"] != "TransactionCanceledException":
        return False
    reasons = error.response.get("CancellationReasons") or []
    if reasons:
        return reasons[0].get("Code") == "ConditionalCheckFailed"
    return "ConditionalCheckFailed" in error.response["Error"].get("Message", "")
