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
