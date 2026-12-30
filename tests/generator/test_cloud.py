"""Cloud helpers: upload, start the match clock, tail the stream (moto, no real AWS)."""

import io
import json

import boto3
import pytest
from moto import mock_aws

from generator import cloud
from services.common.envelope import Envelope
from services.publisher.handler import put_all

REGION = "eu-central-1"


class FakeClock:
    def __init__(self):
        self.t = 0.0

    def monotonic(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds


@pytest.fixture
def aws():
    with mock_aws():
        yield


@pytest.fixture
def stream(aws):
    kinesis = boto3.client("kinesis", region_name=REGION)
    kinesis.create_stream(StreamName=cloud.STREAM_NAME, ShardCount=1)
    return kinesis


def put(kinesis, envelopes: list[Envelope]) -> None:
    records = [
        {
            "Data": e.with_emitted_at("2026-12-30T12:00:00.000Z").to_json().encode(),
            "PartitionKey": e.match_id,
        }
        for e in envelopes
    ]
    put_all(kinesis, cloud.STREAM_NAME, records, sleep=lambda _: None)


def run_tail(kinesis, **kwargs):
    clock = FakeClock()
    out = io.StringIO()
    result = cloud.tail(
        kinesis, from_start=True, out=out, sleep=clock.sleep, monotonic=clock.monotonic, **kwargs
    )
    return result, out.getvalue()


def test_core_outputs_explain_a_missing_stack(aws):
    with pytest.raises(cloud.CloudError, match="make core-up"):
        cloud.core_outputs(boto3.client("cloudformation", region_name=REGION))


def test_missing_stream_says_matchday_up(aws):
    with pytest.raises(cloud.CloudError, match="make matchday-up"):
        cloud.ensure_stream_active(boto3.client("kinesis", region_name=REGION))


def test_active_stream_passes(stream):
    cloud.ensure_stream_active(stream)


def test_upload_writes_the_match_file(aws, match_small):
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(
        Bucket="match-bucket", CreateBucketConfiguration={"LocationConstraint": REGION}
    )
    key = cloud.upload_match(s3, "match-bucket", match_small)
    assert key == "matches/3895232.json"
    body = json.loads(s3.get_object(Bucket="match-bucket", Key=key)["Body"].read())
    assert body["match"]["homeTeam"] == "Bayer Leverkusen"
    assert len(body["events"]) == len(match_small.events)


def test_start_replay_passes_match_and_speed(aws):
    sfn = boto3.client("stepfunctions", region_name=REGION)
    arn = sfn.create_state_machine(
        name="clock",
        definition=json.dumps({"StartAt": "S", "States": {"S": {"Type": "Succeed"}}}),
        roleArn="arn:aws:iam::123456789012:role/test",
    )["stateMachineArn"]
    execution = cloud.start_replay(sfn, arn, "3895232", 10)
    described = sfn.describe_execution(executionArn=execution)
    assert json.loads(described["input"]) == {"matchId": "3895232", "speed": 10}
    assert described["name"].startswith("3895232-10x-")


def test_tail_prints_the_match_in_order_and_stops_after_full_time(stream, match_small):
    put(stream, match_small.events)
    result, printed = run_tail(stream, match_id="3895232")

    assert result.received == len(match_small.events)
    assert result.in_order
    assert result.goals == {"Bayer Leverkusen": 3, "Bayern Munich": 0}
    assert "[3-0]" in printed
    assert result.lags_ms  # arrival time minus emittedAt


def test_tail_reports_out_of_order_and_duplicates(stream, match_small):
    first, second, third = match_small.events[:3]
    final = next(e for e in match_small.events if e.type == "Half End" and e.period == 2)
    put(stream, [first, third, second, second, final])
    result, printed = run_tail(stream)

    assert result.out_of_order == 1
    assert result.duplicates == 1
    assert "OUT OF ORDER" in printed


def test_tail_filters_other_matches_and_skips_garbage(stream, match_small):
    stream.put_record(StreamName=cloud.STREAM_NAME, Data=b"not json", PartitionKey="x")
    final = next(e for e in match_small.events if e.type == "Half End" and e.period == 2)
    other = Envelope.from_dict({**final.to_dict(), "matchId": "other", "eventId": "x-1"})
    put(stream, [other, final])
    result, _ = run_tail(stream, match_id="3895232")

    assert result.skipped == 1
    assert result.received == 1


def test_console_url_points_to_frankfurt():
    url = cloud.console_url("arn:aws:states:eu-central-1:123456789012:execution:clock:x")
    assert url.startswith("https://eu-central-1.console.aws.amazon.com/states/")


def test_client_refuses_the_default_profile(monkeypatch):
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.delenv("AWS_ACCESS_KEY_ID", raising=False)
    with pytest.raises(cloud.CloudError, match="AWS_PROFILE"):
        cloud.client("s3")
