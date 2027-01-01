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


# --- Phase 3: state, poison, DLQ, Athena ---


TABLE = "matchday-match-state"


@pytest.fixture
def table(aws):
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
    return dynamodb


def _store_match(dynamodb):
    from services.processor.state import to_dynamo

    items = [
        {
            "pk": "MATCH#m1",
            "sk": "STATE",
            "homeTeam": "Home FC",
            "awayTeam": "Away United",
            "homeGoals": 2,
            "homeShots": 5,
            "awayShots": 3,
            "homeXg": 1.234,
            "awayXg": 0.5,
            "status": "Full time",
            "matchClock": "95:41",
            "period": 2,
            "keyEvents": 2,
            "lastSeq": 4000,
        },
        {
            "pk": "MATCH#m1",
            "sk": "EVENT#000010#a",
            "matchClock": "12:00",
            "type": "Shot",
            "team": "Home FC",
            "player": "A. Striker",
            "details": {"outcome": "Goal", "statsbombXg": 0.31},
            "xg": 0.2875,
            "isGoal": True,
        },
        {"pk": "MATCH#other", "sk": "STATE", "homeGoals": 9},
    ]
    for item in items:
        dynamodb.put_item(TableName=TABLE, Item=to_dynamo(item))


def test_format_state_shows_score_counts_and_a_stable_fingerprint(table):
    _store_match(table)
    items = cloud.match_items(table, TABLE, "m1")
    assert [item["sk"] for item in items] == ["EVENT#000010#a", "STATE"]
    lines = cloud.format_state(items)
    assert lines[0].startswith("Home FC 2-0 Away United   Full time, clock 95:41")
    assert "shots (on target): 5 (0) - 3 (0)" in lines
    assert lines[1] == "xG:                1.23 - 0.50"
    assert any(line.endswith("GOAL  xG 0.29") for line in lines)
    assert any("GOAL" in line and "A. Striker" in line for line in lines)
    assert lines[-1] == f"fingerprint: {cloud.state_fingerprint(items)}"
    assert cloud.state_fingerprint(items) == cloud.state_fingerprint(
        cloud.match_items(table, TABLE, "m1")
    )


def test_format_state_without_state():
    assert "No state yet" in cloud.format_state([])[0]


def test_reset_state_deletes_only_that_match(table):
    _store_match(table)
    assert cloud.reset_state(table, TABLE, "m1") == 2
    assert cloud.match_items(table, TABLE, "m1") == []
    assert len(cloud.match_items(table, TABLE, "other")) == 1


def test_poison_record_is_not_an_envelope(stream):
    from services.common.envelope import EnvelopeError

    sequence = cloud.put_poison(stream, "m1")
    shard = stream.list_shards(StreamName=cloud.STREAM_NAME)["Shards"][0]["ShardId"]
    iterator = stream.get_shard_iterator(
        StreamName=cloud.STREAM_NAME,
        ShardId=shard,
        ShardIteratorType="AT_SEQUENCE_NUMBER",
        StartingSequenceNumber=sequence,
    )["ShardIterator"]
    record = stream.get_records(ShardIterator=iterator)["Records"][0]
    assert record["PartitionKey"] == "m1"
    with pytest.raises(EnvelopeError):
        Envelope.from_json(record["Data"].decode())


def test_dlq_message_points_back_into_the_stream(stream):
    good = b'{"good": 1}\n'
    stream.put_record(StreamName=cloud.STREAM_NAME, Data=good, PartitionKey="m1")
    sequence = cloud.put_poison(stream, "m1")
    stream.put_record(StreamName=cloud.STREAM_NAME, Data=good, PartitionKey="m1")
    shard = stream.list_shards(StreamName=cloud.STREAM_NAME)["Shards"][0]["ShardId"]

    sqs = boto3.client("sqs", region_name=REGION)
    url = sqs.create_queue(QueueName="matchday-processor-dlq")["QueueUrl"]
    body = {
        "requestContext": {"condition": "RetryAttemptsExhausted", "approximateInvokeCount": 4},
        "KinesisBatchInfo": {
            "shardId": shard,
            "startSequenceNumber": sequence,
            "endSequenceNumber": sequence,
            "batchSize": 1,
        },
    }
    sqs.send_message(QueueUrl=url, MessageBody=json.dumps(body))

    entries = cloud.read_dlq(sqs, url, stream)
    assert len(entries) == 1
    entry = entries[0]
    assert (entry.condition, entry.attempts, entry.batch_size) == ("RetryAttemptsExhausted", 4, 1)
    assert len(entry.records) == 1
    assert b"not an event envelope" in entry.records[0]


class FakeAthena:
    def __init__(self, states):
        self.states = list(states)
        self.started = None

    def get_named_query(self, NamedQueryId):
        return {"NamedQuery": {"QueryString": "SELECT 1", "Database": "matchday"}}

    def start_query_execution(self, **kwargs):
        self.started = kwargs
        return {"QueryExecutionId": "q1"}

    def get_query_execution(self, QueryExecutionId):
        state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
        return {
            "QueryExecution": {
                "Status": {"State": state, "StateChangeReason": "bad"},
                "Statistics": {"DataScannedInBytes": 12345, "TotalExecutionTimeInMillis": 800},
            }
        }

    def get_query_results(self, QueryExecutionId):
        rows = [["matchid", "team", "shots"], ["3895232", "Bayer Leverkusen", "15"]]
        return {"ResultSet": {"Rows": [{"Data": [{"VarCharValue": v} for v in r]} for r in rows]}}


def test_run_named_query_waits_and_returns_rows():
    athena = FakeAthena(["QUEUED", "RUNNING", "SUCCEEDED"])
    clock = FakeClock()
    result = cloud.run_named_query(athena, "id", "matchday", sleep=clock.sleep)
    assert athena.started["WorkGroup"] == "matchday"
    assert result.columns == ["matchid", "team", "shots"]
    assert result.rows == [["3895232", "Bayer Leverkusen", "15"]]
    assert (result.scanned_bytes, clock.t) == (12345, 2.0)
    assert cloud.format_table(result.columns, result.rows)[2] == "3895232  Bayer Leverkusen  15"


def test_run_named_query_reports_failure():
    with pytest.raises(cloud.CloudError, match="failed: bad"):
        cloud.run_named_query(FakeAthena(["FAILED"]), "id", "matchday", sleep=lambda _: None)


def test_missing_phase3_output_says_what_to_run():
    with pytest.raises(cloud.CloudError, match="make core-up"):
        cloud.require_output({}, "MatchStateTableName")


# --- Phase 5: fan page upload and latency ---


class FakeCloudFront:
    def __init__(self):
        self.invalidations = []

    def create_invalidation(self, DistributionId, InvalidationBatch):
        self.invalidations.append((DistributionId, InvalidationBatch))
        return {"Invalidation": {"Id": "I1"}}


def test_fan_settings_say_fan_up_when_missing(aws):
    with pytest.raises(cloud.CloudError, match="make fan-up"):
        cloud.fan_settings(boto3.client("ssm", region_name=REGION))


def test_fan_settings_read_the_three_parameters(aws):
    ssm = boto3.client("ssm", region_name=REGION)
    for name, value in zip(
        cloud.FAN_PARAMS.values(), ["b", "E123", "d.cloudfront.net"], strict=True
    ):
        ssm.put_parameter(Name=name, Value=value, Type="String")
    assert cloud.fan_settings(ssm) == {
        "bucket": "b",
        "distribution": "E123",
        "domain": "d.cloudfront.net",
    }


def test_upload_site_syncs_types_deletes_old_files_and_invalidates(aws, tmp_path):
    (tmp_path / "index.html").write_text("<!DOCTYPE html>", encoding="utf-8")
    (tmp_path / "app.js").write_text("1", encoding="utf-8")
    (tmp_path / "notes.txt~").write_text("backup", encoding="utf-8")
    s3 = boto3.client("s3", region_name=REGION)
    s3.create_bucket(Bucket="site", CreateBucketConfiguration={"LocationConstraint": REGION})
    s3.put_object(Bucket="site", Key="old.js", Body=b"x")
    front = FakeCloudFront()
    uploaded, deleted = cloud.upload_site(s3, front, "site", "E123", tmp_path)
    assert uploaded == ["app.js", "index.html"]
    assert deleted == ["old.js"]
    head = s3.head_object(Bucket="site", Key="index.html")
    assert head["ContentType"] == "text/html; charset=utf-8"
    assert head["CacheControl"] == "public, max-age=60"
    ((distribution, batch),) = front.invalidations
    assert distribution == "E123"
    assert batch["Paths"] == {"Quantity": 1, "Items": ["/*"]}


class FakeCloudWatch:
    def __init__(self, points):
        self.points = points
        self.calls = []

    def get_metric_statistics(self, **kwargs):
        self.calls.append(kwargs)
        return {"Datapoints": self.points.get(kwargs["MetricName"], [])}


def test_latency_reads_percentiles_of_both_lag_metrics():
    from datetime import UTC, datetime

    watch = FakeCloudWatch(
        {
            "EmitToPublishMs": [
                {
                    "SampleCount": 98.0,
                    "Maximum": 2400.0,
                    "ExtendedStatistics": {"p50": 1250.0, "p95": 2150.5, "p99": 2390.0},
                }
            ]
        }
    )
    results = cloud.latency(watch, minutes=60, now=datetime(2027, 1, 1, 12, tzinfo=UTC))
    assert results["EmitToProcessMs"] == {}
    assert results["EmitToPublishMs"]["p95"] == 2150.5
    call = watch.calls[1]
    assert call["Period"] == 3600
    assert call["Dimensions"] == [{"Name": "service", "Value": "processor"}]
    assert call["ExtendedStatistics"] == ["p50", "p95", "p99"]
    lines = cloud.format_latency(results, 60)
    assert "no data" in lines[2]
    assert lines[3].split() == ["EmitToPublishMs", "1,250", "2,150", "2,390", "2,400", "98"]
