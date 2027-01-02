"""Phase 6 helpers: run the load test, read what it did to the stream, and what a day cost.

- run_load_test: invokes the loadgen Lambda once per step (N matches of tracking data for S s).
- load_report: one row per minute from CloudWatch: what the shard took in, what it refused, and
  how far each consumer (Lambda processor, Fargate task) fell behind.
- goal_event / check_commentary: invoke the commentary Lambda for a goal that is already stored,
  to test the layer, the Bedrock permission and model access before a billed session.
- cost_report: Cost Explorer for one day, by service, with credits and refunds left out, once for
  the project tag and once for the whole account. Each Cost Explorer call costs $0.01.

All read-only except the loadgen invocations, which write to the stream (that is the test).
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from generator.cloud import CloudError
from infra.stacks.names import (
    COMMENTARY_FUNCTION_NAME,
    LOADGEN_FUNCTION_NAME,
    PROCESSOR_FUNCTION_NAME,
    STREAM_NAME,
)

DEFAULT_STEPS = (1, 5, 10, 20, 30, 40, 50)
MAX_MATCHES = 80
MAX_SECONDS = 90


def parse_steps(text: str) -> list[int]:
    try:
        steps = [int(part) for part in text.split(",") if part.strip()]
    except ValueError as error:
        raise CloudError(f"STEPS must be numbers like 1,5,10, got {text!r}") from error
    if not steps or any(not 1 <= step <= MAX_MATCHES for step in steps):
        raise CloudError(f"every step must be 1-{MAX_MATCHES} matches, got {text!r}")
    return steps


def invoke_step(lambda_client, matches: int, seconds: int) -> dict:
    response = lambda_client.invoke(
        FunctionName=LOADGEN_FUNCTION_NAME,
        Payload=json.dumps({"matches": matches, "seconds": seconds}).encode(),
    )
    payload = json.loads(response["Payload"].read() or b"{}")
    if response.get("FunctionError"):
        raise CloudError(f"loadgen failed at {matches} matches: {payload.get('errorMessage')}")
    return payload


def run_load_test(
    lambda_client,
    steps: list[int],
    seconds: int,
    *,
    pause: float = 20.0,
    sleep: Callable[[float], None] = time.sleep,
    on_step: Callable[[dict], None] | None = None,
) -> list[dict]:
    """One step after the other, with a pause so each shows up as its own CloudWatch minute."""
    if not 10 <= seconds <= MAX_SECONDS:
        raise CloudError(f"SECONDS must be 10-{MAX_SECONDS}, got {seconds}")
    results = []
    for index, matches in enumerate(steps):
        result = invoke_step(lambda_client, matches, seconds)
        results.append(result)
        if on_step:
            on_step(result)
        if index < len(steps) - 1:
            sleep(pause)
    return results


STEP_COLUMNS = (
    ("matches", "matches", "{:>7}"),
    ("startedAt", "started (UTC)", "{:>13}"),
    ("targetRecordsPerSecond", "target/s", "{:>9}"),
    ("offeredRecordsPerSecond", "offered/s", "{:>10}"),
    ("acceptedRecordsPerSecond", "accepted/s", "{:>11}"),
    ("acceptedKBPerSecond", "KB/s", "{:>7}"),
    ("throttledRecords", "throttled", "{:>10}"),
    ("putLatencyMsP95", "put p95 ms", "{:>11}"),
    ("lateTicks", "late", "{:>5}"),
)


def format_step_header() -> str:
    return "".join(fmt.format(title) for _, title, fmt in STEP_COLUMNS)


def format_step(result: dict) -> str:
    cells = []
    for key, _, fmt in STEP_COLUMNS:
        value = result.get(key)
        if key == "startedAt" and isinstance(value, str):
            value = value[11:19]
        cells.append(fmt.format("-" if value is None else value))
    return "".join(cells)


# --- load report ------------------------------------------------------------------------------

# (id, title, namespace, metric, dimensions, statistic, scale): scale turns a per-minute sum into
# a per-second rate or bytes into KB.
_KINESIS = [{"Name": "StreamName", "Value": STREAM_NAME}]
_PROCESSOR = [{"Name": "FunctionName", "Value": PROCESSOR_FUNCTION_NAME}]
_PROCESSOR_EMF = [{"Name": "service", "Value": "processor"}]
_FARGATE = [{"Name": "service", "Value": "fargate-consumer"}]
REPORT_METRICS = (
    ("inrec", "in rec/s", "AWS/Kinesis", "IncomingRecords", _KINESIS, "Sum", 1 / 60),
    ("inkb", "in KB/s", "AWS/Kinesis", "IncomingBytes", _KINESIS, "Sum", 1 / 60 / 1000),
    (
        "wthr",
        "write thr",
        "AWS/Kinesis",
        "WriteProvisionedThroughputExceeded",
        _KINESIS,
        "Sum",
        1,
    ),
    ("rthr", "read thr", "AWS/Kinesis", "ReadProvisionedThroughputExceeded", _KINESIS, "Sum", 1),
    ("lage", "λ age s", "AWS/Lambda", "IteratorAge", _PROCESSOR, "Maximum", 1 / 1000),
    ("linv", "λ inv", "AWS/Lambda", "Invocations", _PROCESSOR, "Sum", 1),
    ("ldur", "λ ms", "AWS/Lambda", "Duration", _PROCESSOR, "Average", 1),
    ("lerr", "λ err", "AWS/Lambda", "Errors", _PROCESSOR, "Sum", 1),
    ("lfr", "λ fr/s", "Matchday", "TrackingFrames", _PROCESSOR_EMF, "Sum", 1 / 60),
    ("ffr", "F fr/s", "Matchday", "FramesConsumed", _FARGATE, "Sum", 1 / 60),
    ("fbeh", "F behind s", "Matchday", "MillisBehindLatest", _FARGATE, "Maximum", 1 / 1000),
    ("fthr", "F thr", "Matchday", "ReadThrottled", _FARGATE, "Sum", 1),
)


def load_report(cloudwatch, *, minutes: int = 15, now: datetime | None = None) -> list[dict]:
    """One dict per minute with the REPORT_METRICS values (None where a metric has no data)."""
    end = (now or datetime.now(UTC)).replace(second=0, microsecond=0)
    start = end - timedelta(minutes=minutes)
    queries = [
        {
            "Id": metric_id,
            "MetricStat": {
                "Metric": {"Namespace": namespace, "MetricName": name, "Dimensions": dims},
                "Period": 60,
                "Stat": stat,
            },
            "ReturnData": True,
        }
        for metric_id, _, namespace, name, dims, stat, _ in REPORT_METRICS
    ]
    values: dict[str, dict[datetime, float]] = {}
    token = None
    while True:
        kwargs = {"MetricDataQueries": queries, "StartTime": start, "EndTime": end}
        if token:
            kwargs["NextToken"] = token
        response = cloudwatch.get_metric_data(**kwargs)
        for result in response["MetricDataResults"]:
            series = values.setdefault(result["Id"], {})
            series.update(zip(result["Timestamps"], result["Values"], strict=True))
        token = response.get("NextToken")
        if not token:
            break
    scale = {metric_id: factor for metric_id, *_, factor in REPORT_METRICS}
    rows = []
    for offset in range(minutes):
        minute = start + timedelta(minutes=offset)
        row: dict = {"minute": minute}
        for metric_id in scale:
            raw = _at(values.get(metric_id, {}), minute)
            row[metric_id] = None if raw is None else raw * scale[metric_id]
        rows.append(row)
    return rows


def _at(series: dict[datetime, float], minute: datetime) -> float | None:
    for stamp, value in series.items():
        if (stamp if stamp.tzinfo else stamp.replace(tzinfo=UTC)) == minute:
            return value
    return None


def format_report(rows: list[dict]) -> list[str]:
    titles = [title for _, title, *_ in REPORT_METRICS]
    lines = ["minute" + "".join(f"{title:>11}" for title in titles)]
    for row in rows:
        cells = []
        for metric_id, *_ in REPORT_METRICS:
            value = row[metric_id]
            cells.append("-" if value is None else f"{value:,.1f}".removesuffix(".0"))
        lines.append(row["minute"].strftime("%H:%M ") + "".join(f"{c:>11}" for c in cells))
    lines.append(
        "thr = throttled requests; λ = Lambda processor, F = Fargate consumer; age/behind = "
        "how far the consumer trails the newest record (max in the minute)."
    )
    return lines


# --- cost report ------------------------------------------------------------------------------

NOT_CREDITS = {"Not": {"Dimensions": {"Key": "RECORD_TYPE", "Values": ["Credit", "Refund"]}}}
PROJECT_TAG = {"Tags": {"Key": "project", "Values": ["matchday"]}}


def _costs_by_service(ce, day: date, cost_filter: dict) -> dict[str, float]:
    response = ce.get_cost_and_usage(
        TimePeriod={"Start": day.isoformat(), "End": (day + timedelta(days=1)).isoformat()},
        Granularity="DAILY",
        Metrics=["UnblendedCost"],
        Filter=cost_filter,
        GroupBy=[{"Type": "DIMENSION", "Key": "SERVICE"}],
    )
    costs: dict[str, float] = {}
    for period in response["ResultsByTime"]:
        for group in period.get("Groups", []):
            amount = float(group["Metrics"]["UnblendedCost"]["Amount"])
            costs[group["Keys"][0]] = costs.get(group["Keys"][0], 0.0) + amount
    return costs


def cost_report(ce, day: date) -> dict[str, dict[str, float]]:
    """Two Cost Explorer calls ($0.01 each): the project tag, and the whole account."""
    return {
        "tagged": _costs_by_service(ce, day, {"And": [PROJECT_TAG, NOT_CREDITS]}),
        "account": _costs_by_service(ce, day, NOT_CREDITS),
    }


def format_cost(report: dict[str, dict[str, float]], day: date) -> list[str]:
    tagged, account = report["tagged"], report["account"]
    services = sorted(set(tagged) | set(account), key=lambda s: -account.get(s, tagged.get(s, 0)))
    lines = [
        f"Cost on {day.isoformat()} (UTC), credits and refunds excluded (Cost Explorer):",
        f"{'service':<44}{'project tag':>14}{'account':>14}",
    ]
    for service in services:
        lines.append(
            f"{service[:43]:<44}{_usd(tagged.get(service)):>14}{_usd(account.get(service)):>14}"
        )
    total_tagged, total_account = sum(tagged.values()), sum(account.values())
    lines.append(f"{'total':<44}{_usd(total_tagged):>14}{_usd(total_account):>14}")
    lines.append(
        f"= {total_tagged * 100:.2f} cents with the project tag, {total_account * 100:.2f} cents "
        "for the account. Untagged usage (e.g. CloudWatch metrics) shows only under account."
    )
    return lines


def _usd(value: float | None) -> str:
    return "-" if value is None else f"${value:,.4f}"


def yesterday(today: date | None = None) -> date:
    return (today or datetime.now(UTC).date()) - timedelta(days=1)


# --- commentary check ---------------------------------------------------------------------------


def goal_event(items: list[dict]) -> dict:
    """A MatchGoal event for the last stored goal, as the processor would have sent it."""
    state = next((item for item in items if item.get("sk") == "STATE"), None)
    goals = sorted(
        (item for item in items if item.get("isGoal")), key=lambda item: item.get("seq", 0)
    )
    if state is None or not goals:
        raise CloudError("no stored goal for this match: replay it once (make replay) first")
    goal = goals[-1]
    score = {"home": 0, "away": 0}
    for item in goals:
        score[item["scoringSide"]] += 1
    detail = {
        "matchId": goal["matchId"],
        "eventId": goal["eventId"],
        "seq": goal["seq"],
        "matchClock": goal["matchClock"],
        "team": goal["team"],
        "side": goal["scoringSide"],
        "player": goal.get("player"),
        "ownGoal": goal.get("type") == "Own Goal For",
        "homeTeam": state["homeTeam"],
        "awayTeam": state["awayTeam"],
        "score": score,
        "xg": goal.get("xg"),
    }
    return {"source": "matchday.processor", "detail-type": "MatchGoal", "detail": detail}


def check_commentary(lambda_client, event: dict) -> dict:
    response = lambda_client.invoke(
        FunctionName=COMMENTARY_FUNCTION_NAME, Payload=json.dumps(event).encode()
    )
    payload = json.loads(response["Payload"].read() or b"{}")
    if response.get("FunctionError"):
        raise CloudError(f"commentary Lambda failed: {payload.get('errorMessage')}")
    return payload
