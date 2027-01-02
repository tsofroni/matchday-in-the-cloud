"""web/demo.json: the live messages the processor would send for the test fixture, no AWS.

The fan page plays them back with ?demo=1 (make web-local), so the page can be built, checked and
screenshotted without deploying anything. The messages come from the real Processor, run against
an in-memory DynamoDB (moto, from requirements-dev.txt), one batch per match minute as the
publisher sends them. Regenerate after changing the processor or the message shape:
python -m generator demo-page
"""

from __future__ import annotations

import base64
import json
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path
from typing import Any

FIXTURE = Path(__file__).resolve().parent.parent / "tests" / "fixtures" / "match_small.json"
DEMO_PATH = Path(__file__).resolve().parent.parent / "web" / "demo.json"
FIXED_NOW = datetime(2027, 1, 1, 12, 0, 0, tzinfo=UTC)  # deterministic publishedAt
TABLE = "demo-match-state"
BUCKET = "demo-match-bucket"
REGION = "eu-central-1"


class _Recorder:
    enabled = True

    def __init__(self):
        self.messages: list[dict[str, Any]] = []

    def publish(self, channel: str, message: dict[str, Any]) -> bool:
        self.messages.append(json.loads(json.dumps(message)))
        return True


def _record(data: bytes, sequence: int) -> dict:
    return {
        "eventSource": "aws:kinesis",
        "eventID": f"shardId-000000000000:{sequence}",
        "kinesis": {
            "partitionKey": "demo",
            "sequenceNumber": str(sequence),
            "data": base64.b64encode(data).decode(),
        },
    }


def build_demo(fixture: Path = FIXTURE) -> dict[str, Any]:
    import boto3
    from moto import mock_aws

    from services.common.envelope import Envelope
    from services.processor.handler import Processor
    from services.processor.state import MatchStateStore

    raw = fixture.read_bytes()
    envelopes = [Envelope.from_dict(e) for e in json.loads(raw)["events"]]
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": REGION})
        match_id = envelopes[0].match_id
        s3.put_object(Bucket=BUCKET, Key=f"matches/{match_id}.json", Body=raw)
        dynamodb = boto3.client("dynamodb", region_name=REGION)
        dynamodb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "pk", "KeyType": "HASH"},
                {"AttributeName": "sk", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "pk", "AttributeType": "S"},
                {"AttributeName": "sk", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        recorder = _Recorder()
        processor = Processor(
            store=MatchStateStore(dynamodb, TABLE),
            s3=s3,
            events=_NoGoals(),
            bucket=BUCKET,
            now=lambda: FIXED_NOW,
            live=recorder,
        )
        sequence = 1000
        minute = lambda e: (e.period, e.clock_seconds // 60)  # noqa: E731
        for _, group in groupby(sorted(envelopes, key=lambda e: e.seq), key=minute):
            records = []
            for envelope in group:
                records.append(_record(envelope.to_json().encode(), sequence))
                sequence += 1
            processor.process({"Records": records}, None)
    return {
        "note": "Recorded live messages for the test fixture (Leverkusen 3-0 Bayern, StatsBomb "
        "open data). Written by python -m generator demo-page. The commentary lines are fixed "
        "sample text to show the layout: no model is called for the demo.",
        "updates": with_sample_commentary(recorder.messages),
    }


def with_sample_commentary(updates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """After each update with a goal, a commentary message like the one the Lambda sends."""
    result = []
    for update in updates:
        result.append(update)
        for event in update["events"]:
            if event.get("isGoal"):
                minute = int(event["matchClock"].split(":")[0])
                result.append(
                    {
                        "type": "commentary",
                        "matchId": update["matchId"],
                        "eventId": event["eventId"],
                        "text": f"Sample text, not written by a model: {event.get('player')} "
                        f"scores for {event['team']} in minute {minute}.",
                        "publishedAt": update["publishedAt"],
                    }
                )
    return result


class _NoGoals:
    """EventBridge stand-in: the demo needs no goal emails."""

    def put_events(self, Entries):
        return {"FailedEntryCount": 0, "Entries": [{"EventId": "demo"} for _ in Entries]}


def write_demo(path: Path = DEMO_PATH) -> Path:
    demo = build_demo()
    path.write_text(
        json.dumps(demo, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n"
    )
    return path
