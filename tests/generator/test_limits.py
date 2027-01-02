"""Phase 6 helpers: load-test steps, load report, Cost Explorer and the commentary check."""

import io
import json
from datetime import UTC, date, datetime

import pytest

from generator import limits
from generator.cloud import CloudError


class FakeLambda:
    def __init__(self, payloads, error=False):
        self.payloads = list(payloads)
        self.error = error
        self.calls = []

    def invoke(self, FunctionName, Payload):
        self.calls.append((FunctionName, json.loads(Payload)))
        response = {"Payload": io.BytesIO(json.dumps(self.payloads.pop(0)).encode())}
        if self.error:
            response["FunctionError"] = "Unhandled"
        return response


def test_steps_are_parsed_and_checked():
    assert limits.parse_steps("1, 5,10") == [1, 5, 10]
    for bad in ("", "0", "81", "a,b"):
        with pytest.raises(CloudError):
            limits.parse_steps(bad)


def test_run_load_test_invokes_one_step_after_the_other_with_pauses():
    client = FakeLambda([{"matches": 1}, {"matches": 5}])
    pauses = []
    seen = []
    results = limits.run_load_test(
        client, [1, 5], 60, pause=20, sleep=pauses.append, on_step=seen.append
    )
    assert [c[1] for c in client.calls] == [
        {"matches": 1, "seconds": 60},
        {"matches": 5, "seconds": 60},
    ]
    assert all(c[0] == "matchday-loadgen" for c in client.calls)
    assert pauses == [20]
    assert results == seen


def test_a_failing_step_stops_the_test():
    client = FakeLambda([{"errorMessage": "boom"}], error=True)
    with pytest.raises(CloudError, match="boom"):
        limits.run_load_test(client, [1], 60, sleep=lambda _: None)


def test_step_seconds_are_checked():
    with pytest.raises(CloudError):
        limits.run_load_test(FakeLambda([]), [1], 5)


def test_step_row_shows_time_and_rates():
    row = limits.format_step(
        {
            "matches": 40,
            "startedAt": "2027-01-02T12:03:00.000Z",
            "targetRecordsPerSecond": 1000,
            "offeredRecordsPerSecond": 1000.0,
            "acceptedRecordsPerSecond": 912.5,
            "acceptedKBPerSecond": 510.0,
            "throttledRecords": 5250,
            "putLatencyMsP95": 41.0,
            "lateTicks": 0,
        }
    )
    assert "12:03:00" in row and "912.5" in row and "5250" in row
    assert len(limits.format_step_header()) == len(row)


class FakeCloudWatch:
    def __init__(self, start):
        self.start = start
        self.kwargs = None

    def get_metric_data(self, **kwargs):
        self.kwargs = kwargs
        results = []
        for query in kwargs["MetricDataQueries"]:
            if query["Id"] == "inrec":
                results.append({"Id": "inrec", "Timestamps": [self.start], "Values": [60_000.0]})
            elif query["Id"] == "lage":
                results.append({"Id": "lage", "Timestamps": [self.start], "Values": [12_000.0]})
            else:
                results.append({"Id": query["Id"], "Timestamps": [], "Values": []})
        return {"MetricDataResults": results}


def test_load_report_turns_sums_into_rates_per_minute():
    now = datetime(2027, 1, 2, 12, 5, 30, tzinfo=UTC)
    start = datetime(2027, 1, 2, 12, 3, tzinfo=UTC)
    cloudwatch = FakeCloudWatch(start)
    rows = limits.load_report(cloudwatch, minutes=2, now=now)
    assert [r["minute"] for r in rows] == [start, datetime(2027, 1, 2, 12, 4, tzinfo=UTC)]
    assert rows[0]["inrec"] == 1000.0  # 60,000 records in the minute = 1,000 a second
    assert rows[0]["lage"] == 12.0  # seconds
    assert rows[1]["inrec"] is None
    ids = {q["Id"] for q in cloudwatch.kwargs["MetricDataQueries"]}
    assert {"wthr", "rthr", "lfr", "ffr", "fbeh"} <= ids
    lines = limits.format_report(rows)
    assert lines[1].startswith("12:03") and "1,000" in lines[1]


class FakeCostExplorer:
    def __init__(self):
        self.calls = []

    def get_cost_and_usage(self, **kwargs):
        self.calls.append(kwargs)
        tagged = "Tags" in json.dumps(kwargs["Filter"])
        groups = [
            {"Keys": ["Amazon Kinesis"], "Metrics": {"UnblendedCost": {"Amount": "0.0093"}}},
        ]
        if not tagged:
            groups.append(
                {"Keys": ["AmazonCloudWatch"], "Metrics": {"UnblendedCost": {"Amount": "0.0021"}}}
            )
        return {"ResultsByTime": [{"Groups": groups}]}


def test_cost_report_excludes_credits_and_compares_tag_with_account():
    ce = FakeCostExplorer()
    report = limits.cost_report(ce, date(2027, 1, 1))
    assert report["tagged"] == {"Amazon Kinesis": 0.0093}
    assert report["account"]["AmazonCloudWatch"] == 0.0021
    assert len(ce.calls) == 2
    for call in ce.calls:
        assert call["TimePeriod"] == {"Start": "2027-01-01", "End": "2027-01-02"}
        assert "Credit" in json.dumps(call["Filter"]) and '"Not"' in json.dumps(call["Filter"])
    lines = limits.format_cost(report, date(2027, 1, 1))
    assert "0.93 cents with the project tag, 1.14 cents for the account" in lines[-1]


def test_yesterday_is_the_default_day():
    assert limits.yesterday(date(2027, 1, 2)) == date(2027, 1, 1)


ITEMS = [
    {"sk": "STATE", "homeTeam": "Bayer Leverkusen", "awayTeam": "Bayern Munich"},
    {
        "sk": "EVENT#000924#a",
        "isGoal": True,
        "scoringSide": "home",
        "seq": 924,
        "matchId": "3895232",
        "eventId": "a",
        "matchClock": "17:35",
        "team": "Bayer Leverkusen",
        "player": "Josip Stanišić",
        "type": "Shot",
        "xg": 0.16,
    },
    {
        "sk": "EVENT#004156#c",
        "isGoal": True,
        "scoringSide": "home",
        "seq": 4156,
        "matchId": "3895232",
        "eventId": "c",
        "matchClock": "94:38",
        "team": "Bayer Leverkusen",
        "player": "Jeremie Frimpong",
        "type": "Shot",
        "xg": 0.0029,
    },
]


def test_goal_event_is_the_last_goal_with_the_score_after_it():
    event = limits.goal_event(ITEMS)
    detail = event["detail"]
    assert event["detail-type"] == "MatchGoal"
    assert detail["player"] == "Jeremie Frimpong"
    assert detail["score"] == {"home": 2, "away": 0}
    assert detail["homeTeam"] == "Bayer Leverkusen"


def test_goal_event_needs_a_stored_goal():
    with pytest.raises(CloudError, match="replay"):
        limits.goal_event(ITEMS[:1])


def test_check_commentary_invokes_the_commentary_function():
    client = FakeLambda([{"status": "published", "text": "Three."}])
    assert limits.check_commentary(client, {"detail": {}})["text"] == "Three."
    assert client.calls[0][0] == "matchday-commentary"
