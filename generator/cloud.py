"""Talk to the deployed pipeline: upload a match, start the match clock, tail the stream.

Uses boto3 with the active AWS_PROFILE, always in eu-central-1. Resource names come from the
CoreStack outputs, so nothing account-specific is stored in the repo.
"""

from __future__ import annotations

import os
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TextIO

from generator.matchfile import Match
from generator.replay import format_line
from services.common.envelope import Envelope, EnvelopeError
from services.common.score import goal_for

REGION = "eu-central-1"
CORE_STACK = "CoreStack"
STREAM_NAME = "matchday-events"  # same as infra/stacks/matchday_stack.py
POLL_SECONDS = 1.0  # a shard allows 5 GetRecords calls per second; 1 per second is plenty


class CloudError(RuntimeError):
    """A precondition in AWS is missing; the message says what to run."""


def client(service: str):
    # Never fall back to the default profile: on this machine it belongs to another account.
    if not os.environ.get("AWS_PROFILE") and not os.environ.get("AWS_ACCESS_KEY_ID"):
        raise CloudError('AWS_PROFILE is not set. In PowerShell: $env:AWS_PROFILE = "matchday"')
    import boto3  # imported here so the local commands work without boto3

    return boto3.client(service, region_name=REGION)


def core_outputs(cfn) -> dict[str, str]:
    try:
        stack = cfn.describe_stacks(StackName=CORE_STACK)["Stacks"][0]
    except Exception as err:  # botocore ClientError, kept generic for the lazy import
        raise CloudError(f"{CORE_STACK} not found: run make core-up first ({err})") from err
    outputs = {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
    for key in ("MatchBucketName", "MatchClockArn"):
        if key not in outputs:
            raise CloudError(f"{CORE_STACK} has no output {key}: run make core-up (Phase 2)")
    return outputs


def match_key(match_id: str) -> str:
    return f"matches/{match_id}.json"


def upload_match(s3, bucket: str, match: Match) -> str:
    key = match_key(match.header["matchId"])
    s3.put_object(
        Bucket=bucket,
        Key=key,
        Body=match.to_json().encode("utf-8"),
        ContentType="application/json",
    )
    return key


def ensure_stream_active(kinesis, stream_name: str = STREAM_NAME) -> None:
    try:
        summary = kinesis.describe_stream_summary(StreamName=stream_name)
    except Exception as err:
        raise CloudError(
            f"Stream {stream_name} not found: deploy it with make matchday-up ({err})"
        ) from err
    status = summary["StreamDescriptionSummary"]["StreamStatus"]
    if status != "ACTIVE":
        raise CloudError(f"Stream {stream_name} is {status}, not ACTIVE: wait a minute")


def start_replay(sfn, state_machine_arn: str, match_id: str, speed: int) -> str:
    import json

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S")
    response = sfn.start_execution(
        stateMachineArn=state_machine_arn,
        name=f"{match_id}-{speed}x-{stamp}",
        input=json.dumps({"matchId": match_id, "speed": speed}),
    )
    return response["executionArn"]


def console_url(execution_arn: str) -> str:
    return (
        f"https://{REGION}.console.aws.amazon.com/states/home?region={REGION}"
        f"#/v2/executions/details/{execution_arn}"
    )


@dataclass
class TailResult:
    received: int = 0
    out_of_order: int = 0
    duplicates: int = 0
    skipped: int = 0
    goals: dict[str, int] = field(default_factory=dict)
    lags_ms: list[float] = field(default_factory=list)

    @property
    def in_order(self) -> bool:
        return self.out_of_order == 0

    def score_line(self) -> str:
        return ", ".join(f"{team} {goals}" for team, goals in self.goals.items())

    def lag_line(self) -> str:
        if not self.lags_ms:
            return "n/a"
        lags = sorted(self.lags_ms)
        p50 = lags[len(lags) // 2]
        p95 = lags[min(len(lags) - 1, int(len(lags) * 0.95))]
        return f"p50 {p50:.0f} ms, p95 {p95:.0f} ms, max {lags[-1]:.0f} ms"


def _lag_ms(envelope: Envelope, arrival: datetime | None) -> float | None:
    if not envelope.emitted_at or arrival is None:
        return None
    emitted = datetime.fromisoformat(envelope.emitted_at.replace("Z", "+00:00"))
    return (arrival - emitted).total_seconds() * 1000


def tail(
    kinesis,
    *,
    match_id: str | None = None,
    from_start: bool = False,
    stream_name: str = STREAM_NAME,
    idle_exit: float = 20.0,
    out: TextIO | None = None,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> TailResult:
    """Print events as they arrive and check their order by seq.

    Stops when no record arrived for `idle_exit` seconds after the final whistle (a Half End in
    period 2 or later), or on Ctrl+C. Reads the single shard of the stream.
    """
    out = out or sys.stdout
    shards = kinesis.list_shards(StreamName=stream_name)["Shards"]
    if len(shards) != 1:
        raise CloudError(f"expected 1 shard in {stream_name}, found {len(shards)}")
    iterator = kinesis.get_shard_iterator(
        StreamName=stream_name,
        ShardId=shards[0]["ShardId"],
        ShardIteratorType="TRIM_HORIZON" if from_start else "LATEST",
    )["ShardIterator"]

    result = TailResult()
    last_seq: dict[str, int] = {}
    seen: set[str] = set()
    final_whistle = False
    last_record = monotonic()
    try:
        while iterator:
            response = kinesis.get_records(ShardIterator=iterator, Limit=1000)
            iterator = response.get("NextShardIterator")
            for record in response["Records"]:
                last_record = monotonic()
                try:
                    envelope = Envelope.from_json(record["Data"].decode("utf-8"))
                except (EnvelopeError, UnicodeDecodeError):
                    result.skipped += 1
                    continue
                if match_id and envelope.match_id != match_id:
                    continue
                if envelope.event_id in seen:
                    result.duplicates += 1
                    continue
                seen.add(envelope.event_id)
                previous = last_seq.get(envelope.match_id)
                if previous is not None and envelope.seq < previous:
                    result.out_of_order += 1
                    print(f"OUT OF ORDER seq {envelope.seq} after {previous}", file=out)
                last_seq[envelope.match_id] = max(envelope.seq, previous or 0)
                result.received += 1

                result.goals.setdefault(envelope.team, 0)
                scorer = goal_for(envelope)
                if scorer is not None:
                    result.goals[scorer] = result.goals.get(scorer, 0) + 1
                lag = _lag_ms(envelope, record.get("ApproximateArrivalTimestamp"))
                if lag is not None:
                    result.lags_ms.append(lag)
                if envelope.type == "Half End" and envelope.period >= 2:
                    final_whistle = True
                score = tuple(result.goals.values()) if scorer else None
                print(format_line(envelope, score), file=out)  # type: ignore[arg-type]
                out.flush()

            if final_whistle and monotonic() - last_record >= idle_exit:
                break
            if not response["Records"] or not response.get("MillisBehindLatest"):
                sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        print("\nTail stopped.", file=out)
    return result


# --- Phase 3: match state, poisoned records, the DLQ and Athena ------------------------------


def require_output(outputs: dict[str, str], key: str) -> str:
    if key not in outputs:
        raise CloudError(f"{CORE_STACK} has no output {key}: run make core-up (Phase 3)")
    return outputs[key]


def match_items(dynamodb, table: str, match_id: str) -> list[dict]:
    """Every item of one match (STATE and EVENT#...), in key order, as plain Python values."""
    from services.processor.state import from_dynamo, match_pk, to_dynamo

    kwargs = {
        "TableName": table,
        "KeyConditionExpression": "pk = :pk",
        "ExpressionAttributeValues": to_dynamo({":pk": match_pk(match_id)}),
        "ConsistentRead": True,
    }
    items: list[dict] = []
    while True:
        page = dynamodb.query(**kwargs)
        items.extend(from_dynamo(item) for item in page["Items"])
        if "LastEvaluatedKey" not in page:
            return items
        kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def state_fingerprint(items: list[dict]) -> str:
    """Short hash of everything stored for a match: equal after two replays = same final state."""
    import hashlib
    import json

    text = json.dumps(items, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def format_state(items: list[dict], last: int = 5) -> list[str]:
    state = next((item for item in items if item["sk"] == "STATE"), None)
    if state is None:
        return ["No state yet for this match: is MatchdayStack up and did a replay run?"]

    def count(side: str, name: str) -> int:
        return int(state.get(f"{side}{name}", 0))

    def xg(side: str) -> float:
        return float(state.get(f"{side}Xg", 0))

    home, away = state.get("homeTeam", "home"), state.get("awayTeam", "away")
    lines = [
        f"{home} {count('home', 'Goals')}-{count('away', 'Goals')} {away}   "
        f"{state.get('status', '?')}, clock {state.get('matchClock', '?')}, "
        f"period {state.get('period', '?')}",
        f"xG:                {xg('home'):.2f} - {xg('away'):.2f}",
        f"shots (on target): {count('home', 'Shots')} ({count('home', 'ShotsOnTarget')}) - "
        f"{count('away', 'Shots')} ({count('away', 'ShotsOnTarget')})",
        f"cards yellow/red:  {count('home', 'YellowCards')}/{count('home', 'RedCards')} - "
        f"{count('away', 'YellowCards')}/{count('away', 'RedCards')}",
        f"key events stored: {state.get('keyEvents', 0)}, last seq {state.get('lastSeq', '?')}",
    ]
    events = [item for item in items if item["sk"].startswith("EVENT#")][-last:]
    if events:
        lines.append(f"last {len(events)} key events:")
        for event in reversed(events):
            outcome = event.get("details", {}).get("outcome") or event.get("details", {}).get(
                "card", ""
            )
            goal = "  GOAL" if event.get("isGoal") else ""
            shot_xg = f"  xG {event['xg']:.2f}" if event.get("xg") is not None else ""
            lines.append(
                f"  {event['matchClock']:>6}  {event['type']:<14} {event['team']:<18} "
                f"{event.get('player') or '':<24} {outcome}{goal}{shot_xg}".rstrip()
            )
    lines.append(f"fingerprint: {state_fingerprint(items)}")
    return lines


def reset_state(dynamodb, table: str, match_id: str) -> int:
    """Delete every item of one match, for a fresh demo. Returns the number deleted."""
    from services.processor.state import to_dynamo

    items = match_items(dynamodb, table, match_id)
    for start in range(0, len(items), 25):
        requests = [
            {"DeleteRequest": {"Key": to_dynamo({"pk": item["pk"], "sk": item["sk"]})}}
            for item in items[start : start + 25]
        ]
        pending = {table: requests}
        while pending:
            pending = dynamodb.batch_write_item(RequestItems=pending).get("UnprocessedItems")
    return len(items)


POISON = {"matchId": "", "hello": "I am not an event envelope"}


def put_poison(kinesis, match_id: str, stream_name: str = STREAM_NAME) -> str:
    """One record the processor cannot read, on the match's partition key. Returns its seq no."""
    import json

    data = json.dumps({**POISON, "matchId": match_id}) + "\n"
    response = kinesis.put_record(
        StreamName=stream_name, Data=data.encode("utf-8"), PartitionKey=match_id
    )
    return response["SequenceNumber"]


@dataclass
class DlqEntry:
    """One on-failure message: the pointer Lambda sent, and the records it points to."""

    condition: str
    attempts: int
    shard_id: str
    start: str
    end: str
    batch_size: int
    records: list[bytes] = field(default_factory=list)


def read_dlq(sqs, queue_url: str, kinesis, *, max_messages: int = 10) -> list[DlqEntry]:
    """Read the DLQ (without deleting) and fetch the records each message points to.

    The on-failure destination of a Kinesis event source mapping receives only metadata: the
    shard and the first and last sequence number of the failed batch. The data stays in the
    stream, so it can be read back only while the stream (24 h retention) still exists.
    """
    import json

    response = sqs.receive_message(
        QueueUrl=queue_url, MaxNumberOfMessages=max_messages, WaitTimeSeconds=1
    )
    entries = []
    for message in response.get("Messages", []):
        body = json.loads(message["Body"])
        info = body["KinesisBatchInfo"]
        entry = DlqEntry(
            condition=body.get("requestContext", {}).get("condition", "?"),
            attempts=int(body.get("requestContext", {}).get("approximateInvokeCount", 0)),
            shard_id=info["shardId"],
            start=info["startSequenceNumber"],
            end=info["endSequenceNumber"],
            batch_size=int(info["batchSize"]),
        )
        iterator = kinesis.get_shard_iterator(
            StreamName=STREAM_NAME,
            ShardId=entry.shard_id,
            ShardIteratorType="AT_SEQUENCE_NUMBER",
            StartingSequenceNumber=entry.start,
        )["ShardIterator"]
        records = kinesis.get_records(ShardIterator=iterator, Limit=entry.batch_size)["Records"]
        entry.records = [
            record["Data"] for record in records if int(record["SequenceNumber"]) <= int(entry.end)
        ]
        entries.append(entry)
    return entries


@dataclass
class QueryResult:
    columns: list[str]
    rows: list[list[str]]
    scanned_bytes: int
    runtime_ms: int


def run_named_query(
    athena,
    query_id: str,
    workgroup: str,
    *,
    sleep: Callable[[float], None] = time.sleep,
    timeout: float = 120.0,
) -> QueryResult:
    named = athena.get_named_query(NamedQueryId=query_id)["NamedQuery"]
    execution_id = athena.start_query_execution(
        QueryString=named["QueryString"],
        QueryExecutionContext={"Database": named["Database"]},
        WorkGroup=workgroup,
    )["QueryExecutionId"]
    waited = 0.0
    while True:
        execution = athena.get_query_execution(QueryExecutionId=execution_id)["QueryExecution"]
        state = execution["Status"]["State"]
        if state == "SUCCEEDED":
            break
        if state in ("FAILED", "CANCELLED"):
            reason = execution["Status"].get("StateChangeReason", "no reason given")
            raise CloudError(f"Athena query {state.lower()}: {reason}")
        if waited >= timeout:
            raise CloudError(f"Athena query still {state} after {timeout:.0f} s")
        sleep(1.0)
        waited += 1.0
    results = athena.get_query_results(QueryExecutionId=execution_id)["ResultSet"]["Rows"]
    table = [[cell.get("VarCharValue", "") for cell in row["Data"]] for row in results]
    stats = execution.get("Statistics", {})
    return QueryResult(
        columns=table[0] if table else [],
        rows=table[1:],
        scanned_bytes=int(stats.get("DataScannedInBytes", 0)),
        runtime_ms=int(stats.get("TotalExecutionTimeInMillis", 0)),
    )


def format_table(columns: list[str], rows: list[list[str]]) -> list[str]:
    widths = [max(len(str(v)) for v in [c, *(r[i] for r in rows)]) for i, c in enumerate(columns)]
    line = "  ".join(f"{c:<{w}}" for c, w in zip(columns, widths, strict=True))
    out = [line, "  ".join("-" * w for w in widths)]
    out += ["  ".join(f"{v:<{w}}" for v, w in zip(r, widths, strict=True)) for r in rows]
    return [row.rstrip() for row in out]
