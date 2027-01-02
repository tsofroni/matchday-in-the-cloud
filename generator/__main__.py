"""Command line: python -m generator <command>, see --help.

Examples (local, no AWS):
  python -m generator matches
  python -m generator replay --match 3895232 --speed 60
  python -m generator replay --synthetic --seed 7 --speed 0 --only Shot
  python -m generator replay --match 3895232 --speed 0 --jsonl > match.jsonl
In the cloud (Phase 2, needs AWS_PROFILE):
  python -m generator upload --match 3895232          CoreStack only, free
  python -m generator cloud-replay --match 3895232 --speed 10   needs MatchdayStack
  python -m generator tail --match 3895232            second terminal, prints the stream
Phase 3 (needs AWS_PROFILE):
  python -m generator state --match 3895232           match state from DynamoDB, fingerprint
  python -m generator poison --match 3895232          put one unreadable record on the stream
  python -m generator dlq                             failed batches and the records they point to
  python -m generator shots                           Athena: shots per team from the archive
Phase 5 (needs AWS_PROFILE):
  python -m generator web-up                          upload web/ to the fan page, invalidate
  python -m generator fan-url --match 3895232         the fan page link
  python -m generator latency --minutes 120           p50/p95/p99 emit-to-process and -publish
  python -m generator demo-page                       web/demo.json for ?demo=1, no AWS
Phase 6:
  python -m generator tracking --seconds 1            print synthetic tracking frames, no AWS
  python -m generator load-test --steps 1,5,10 --seconds 60   loadgen steps (needs MatchdayStack)
  python -m generator load-report --minutes 15        per-minute stream and consumer numbers
  python -m generator cost --day 2027-01-01           Cost Explorer for one day ($0.02 a run)
  python -m generator commentary-check --match 3895232  AI commentary for the last stored goal
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from generator import matchfile, statsbomb
from generator.convert import convert_match
from generator.matchfile import Match
from generator.replay import replay
from generator.synthetic import synthetic_match
from services.common.timeline import match_duration

CONVERTED_DIR = statsbomb.DATA_DIR / "converted"


def converted_path(match_id: str) -> Path:
    return CONVERTED_DIR / f"{match_id}.json"


def load_or_convert(match_id: str) -> Match:
    """Converted match from data/converted/, converting (and downloading) on first use."""
    path = converted_path(match_id)
    if not path.exists():
        print(
            f"Converting match {match_id} (first run downloads it from StatsBomb open data)...",
            file=sys.stderr,
        )
        matchfile.save(convert_match(match_id), path)
    return matchfile.load(path)


def cmd_matches(_: argparse.Namespace) -> int:
    for match in statsbomb.leverkusen_matches():
        print(
            f"{match['match_id']}  {match['match_date']}  week {match['match_week']:>2}  "
            f"{match['home_team']['home_team_name']} {match['home_score']}-{match['away_score']} "
            f"{match['away_team']['away_team_name']}"
        )
    return 0


def cmd_convert(args: argparse.Namespace) -> int:
    match = convert_match(args.match, key_events_only=args.key_events)
    path = matchfile.save(match, Path(args.out) if args.out else converted_path(args.match))
    print(f"Wrote {len(match.events)} events to {path}")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    match = load_or_convert(args.match)
    raw_path = statsbomb.raw_events_path(args.match)
    raw_bytes = raw_path.stat().st_size
    converted_bytes = converted_path(args.match).stat().st_size
    duration = match_duration(match.events)
    home, away = match.computed_score()
    print(f"{match.home} {home}-{away} {match.away}, {match.header['matchDate']}")
    print(f"events:            {len(match.events)}")
    print(f"playing time:      {duration / 60:.1f} min (half-time break skipped)")
    print(f"events per minute: {len(match.events) / (duration / 60):.1f}")
    print(f"replay at 60x:     {duration / 60:.0f} s")
    print(f"raw StatsBomb:     {raw_bytes / 1_000_000:.2f} MB")
    print(
        f"converted:         {converted_bytes / 1_000_000:.2f} MB "
        f"({converted_bytes / raw_bytes:.0%} of raw)"
    )
    print(f"avg envelope:      {converted_bytes / len(match.events):.0f} bytes")
    print("events by type:")
    for type_name, count in Counter(event.type for event in match.events).most_common():
        print(f"  {type_name:<18} {count:>5}")
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    if args.synthetic:
        match = synthetic_match(args.seed)
    elif args.file:
        match = matchfile.load(Path(args.file))
    else:
        match = load_or_convert(args.match)
    only = [name.strip() for name in args.only.split(",")] if args.only else None
    try:
        result = replay(match, args.speed, jsonl=args.jsonl, only=only)
    except KeyboardInterrupt:
        print("\nReplay stopped.", file=sys.stderr)
        return 130
    return 0 if result.score_matches else 1


def _load_source(args: argparse.Namespace) -> Match:
    if getattr(args, "synthetic", False):
        return synthetic_match(args.seed)
    return load_or_convert(args.match)


def cmd_upload(args: argparse.Namespace) -> int:
    from generator import cloud

    match = _load_source(args)
    bucket = cloud.core_outputs(cloud.client("cloudformation"))["MatchBucketName"]
    key = cloud.upload_match(cloud.client("s3"), bucket, match)
    print(
        f"Uploaded {len(match.events)} events of {match.home} vs {match.away} to s3://{bucket}/{key}"
    )
    return 0


def cmd_cloud_replay(args: argparse.Namespace) -> int:
    from generator import cloud

    match = _load_source(args)
    match_id = match.header["matchId"]
    outputs = cloud.core_outputs(cloud.client("cloudformation"))
    cloud.ensure_stream_active(cloud.client("kinesis"))
    if not args.no_upload:
        cloud.upload_match(cloud.client("s3"), outputs["MatchBucketName"], match)
    arn = cloud.start_replay(
        cloud.client("stepfunctions"), outputs["MatchClockArn"], match_id, args.speed
    )
    minutes = match_duration(match.events) / 60
    print(f"Match clock started: {match.home} vs {match.away} at {args.speed}x")
    print(f"About {minutes / args.speed:.0f} minutes of wall clock time.")
    print(f"Watch it in a second terminal: make tail MATCH={match_id}")
    print(f"Execution: {cloud.console_url(arn)}")
    return 0


def cmd_tail(args: argparse.Namespace) -> int:
    from generator import cloud

    kinesis = cloud.client("kinesis")
    cloud.ensure_stream_active(kinesis)
    print(f"Tailing {cloud.STREAM_NAME} (Ctrl+C to stop)...", file=sys.stderr)
    result = cloud.tail(
        kinesis, match_id=args.match, from_start=args.from_start, idle_exit=args.idle_exit
    )
    order = "in order" if result.in_order else f"{result.out_of_order} OUT OF ORDER"
    print(
        f"Received {result.received} events, {order}, {result.duplicates} duplicates, "
        f"{result.skipped} unreadable. Score: {result.score_line() or 'n/a'}. "
        f"Put-to-stream lag: {result.lag_line()}.",
        file=sys.stderr,
    )
    return 0 if result.in_order else 1


def cmd_state(args: argparse.Namespace) -> int:
    from generator import cloud

    outputs = cloud.core_outputs(cloud.client("cloudformation"))
    table = cloud.require_output(outputs, "MatchStateTableName")
    dynamodb = cloud.client("dynamodb")
    if args.reset:
        deleted = cloud.reset_state(dynamodb, table, args.match)
        print(f"Deleted {deleted} items of match {args.match} from {table}.")
        return 0
    for line in cloud.format_state(cloud.match_items(dynamodb, table, args.match)):
        print(line)
    return 0


def cmd_poison(args: argparse.Namespace) -> int:
    from generator import cloud

    kinesis = cloud.client("kinesis")
    cloud.ensure_stream_active(kinesis)
    sequence = cloud.put_poison(kinesis, args.match)
    print(f"Put one poisoned record on {cloud.STREAM_NAME} (partition key {args.match}).")
    print(f"Sequence number: {sequence}")
    print("The processor retries it 3 times, then Lambda sends a pointer to the DLQ.")
    print("Check in about a minute: make dlq")
    return 0


def cmd_dlq(_: argparse.Namespace) -> int:
    from generator import cloud

    outputs = cloud.core_outputs(cloud.client("cloudformation"))
    queue_url = cloud.require_output(outputs, "ProcessorDlqUrl")
    entries = cloud.read_dlq(cloud.client("sqs"), queue_url, cloud.client("kinesis"))
    if not entries:
        print("The DLQ is empty (messages that were read in the last 30 s are hidden briefly).")
        return 0
    for number, entry in enumerate(entries, 1):
        print(
            f"#{number}: {entry.condition} after {entry.attempts} invocations, "
            f"{entry.batch_size} record(s) on {entry.shard_id}"
        )
        print(f"    sequence numbers {entry.start} .. {entry.end}")
        for data in entry.records:
            print(f"    data: {data.decode('utf-8', errors='replace').strip()}")
    return 0


def cmd_shots(_: argparse.Namespace) -> int:
    from generator import cloud

    outputs = cloud.core_outputs(cloud.client("cloudformation"))
    result = cloud.run_named_query(
        cloud.client("athena"),
        cloud.require_output(outputs, "ShotsQueryId"),
        cloud.require_output(outputs, "AthenaWorkGroupName"),
    )
    if not result.rows:
        print("No shots in the archive yet: Firehose writes every 60 s, try again in a minute.")
    for line in cloud.format_table(result.columns, result.rows):
        print(line)
    print(
        f"Scanned {result.scanned_bytes / 1_000_000:.2f} MB in {result.runtime_ms} ms "
        "(Athena bills at least 10 MB per query: $0.00005)."
    )
    return 0


WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def cmd_web_up(_: argparse.Namespace) -> int:
    from generator import cloud

    settings = cloud.fan_settings(cloud.client("ssm"))
    uploaded, deleted = cloud.upload_site(
        cloud.client("s3"),
        cloud.client("cloudfront"),
        settings["bucket"],
        settings["distribution"],
        WEB_DIR,
    )
    print(f"Uploaded {len(uploaded)} files: {', '.join(uploaded)}")
    if deleted:
        print(f"Deleted {len(deleted)} old files: {', '.join(deleted)}")
    print("Invalidated /* (takes about a minute).")
    print(f"Fan page: https://{settings['domain']}/")
    return 0


def cmd_fan_url(args: argparse.Namespace) -> int:
    from generator import cloud

    settings = cloud.fan_settings(cloud.client("ssm"))
    print(f"https://{settings['domain']}/?match={args.match}")
    return 0


def cmd_latency(args: argparse.Namespace) -> int:
    from generator import cloud

    results = cloud.latency(cloud.client("cloudwatch"), minutes=args.minutes)
    for line in cloud.format_latency(results, args.minutes):
        print(line)
    return 0


def cmd_demo_page(_: argparse.Namespace) -> int:
    from generator.demo_page import write_demo

    path = write_demo()
    print(f"Wrote {path}. Open http://localhost:8000/?demo=1 after make web-local.")
    return 0


def cmd_tracking(args: argparse.Namespace) -> int:
    from services.common.tracking import TrackingMatch

    match = TrackingMatch(args.match, seed=args.seed)
    for frame in match.frames(args.seconds):
        print(frame.to_json())
    return 0


def cmd_load_test(args: argparse.Namespace) -> int:
    from botocore.config import Config

    from generator import cloud, limits

    steps = limits.parse_steps(args.steps)
    lambda_client = cloud.client(
        "lambda", config=Config(read_timeout=150, retries={"max_attempts": 1})
    )
    total = len(steps) * (args.seconds + args.pause)
    print(f"Load test: {len(steps)} steps of {args.seconds} s, about {total / 60:.0f} min.")
    print(limits.format_step_header())
    limits.run_load_test(
        lambda_client,
        steps,
        args.seconds,
        pause=args.pause,
        on_step=lambda result: print(limits.format_step(result), flush=True),
    )
    print("Done. Wait 2 minutes for CloudWatch, then: make load-report")
    return 0


def cmd_load_report(args: argparse.Namespace) -> int:
    from generator import cloud, limits

    rows = limits.load_report(cloud.client("cloudwatch"), minutes=args.minutes)
    for line in limits.format_report(rows):
        print(line)
    return 0


def cmd_cost(args: argparse.Namespace) -> int:
    from datetime import date

    from generator import cloud, limits

    day = date.fromisoformat(args.day) if args.day else limits.yesterday()
    report = limits.cost_report(cloud.client("ce", region="us-east-1"), day)
    for line in limits.format_cost(report, day):
        print(line)
    return 0


def cmd_commentary_check(args: argparse.Namespace) -> int:
    from generator import cloud, limits
    from infra.stacks.names import MATCH_STATE_TABLE_NAME

    items = cloud.match_items(cloud.client("dynamodb"), MATCH_STATE_TABLE_NAME, args.match)
    event = limits.goal_event(items)
    detail = event["detail"]
    print(f"Goal: {detail['player']} ({detail['matchClock']}), asking matchday-commentary ...")
    from botocore.config import Config

    # Longer than the function's 60 s timeout, and no retry: a retry would invoke it twice.
    lambda_client = cloud.client(
        "lambda", config=Config(read_timeout=90, retries={"max_attempts": 1})
    )
    result = limits.check_commentary(lambda_client, event)
    status = result.get("status")
    if status in ("published", "stored"):
        print(f"AI commentary: {result['text']}")
    elif status == "exists":
        print("This goal already has a commentary (it is written once): see the fan page.")
    else:
        print(f"No commentary ({status}): {result.get('error', 'no reason given')}")
        print("Logs: CloudWatch log group /aws/lambda/matchday-commentary")
        return 1
    return 0


def _cloud_errors(func):
    def wrapper(args: argparse.Namespace) -> int:
        from generator.cloud import CloudError

        try:
            return func(args)
        except CloudError as err:
            print(f"Error: {err}", file=sys.stderr)
            return 2

    return wrapper


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m generator",
        description="Matchday in the Cloud: StatsBomb converter, local replay, synthetic matches.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("matches", help="list the Leverkusen 2023/24 Bundesliga matches").set_defaults(
        func=cmd_matches
    )

    convert = sub.add_parser("convert", help="download and convert one match")
    convert.add_argument("--match", default=statsbomb.DEFAULT_MATCH_ID)
    convert.add_argument(
        "--key-events",
        action="store_true",
        help="keep only period markers, shots, goals, cards and substitutions",
    )
    convert.add_argument("--out", help="output path (default data/converted/<id>.json)")
    convert.set_defaults(func=cmd_convert)

    stats = sub.add_parser("stats", help="numbers about one match, for the blog post")
    stats.add_argument("--match", default=statsbomb.DEFAULT_MATCH_ID)
    stats.set_defaults(func=cmd_stats)

    play = sub.add_parser("replay", help="replay a match in order at a speed factor")
    source = play.add_mutually_exclusive_group()
    source.add_argument(
        "--match",
        default=statsbomb.DEFAULT_MATCH_ID,
        help=f"StatsBomb match id (default {statsbomb.DEFAULT_MATCH_ID})",
    )
    source.add_argument("--synthetic", action="store_true", help="generate a random match")
    source.add_argument("--file", help="replay a converted match file")
    play.add_argument("--seed", type=int, default=7, help="seed for --synthetic (default 7)")
    play.add_argument(
        "--speed",
        type=float,
        default=60.0,
        help="1 = real time, 60 = a match in about 95 s, 0 = no waiting",
    )
    play.add_argument(
        "--jsonl",
        action="store_true",
        help="print one envelope per line as JSON (status lines go to stderr)",
    )
    play.add_argument("--only", help="comma-separated event types to print, e.g. Shot,Substitution")
    play.set_defaults(func=cmd_replay)

    def add_cloud_source(command: argparse.ArgumentParser) -> None:
        group = command.add_mutually_exclusive_group()
        group.add_argument("--match", default=statsbomb.DEFAULT_MATCH_ID)
        group.add_argument("--synthetic", action="store_true", help="use a synthetic match")
        command.add_argument("--seed", type=int, default=7, help="seed for --synthetic")

    upload = sub.add_parser("upload", help="upload a converted match to the match bucket (AWS)")
    add_cloud_source(upload)
    upload.set_defaults(func=_cloud_errors(cmd_upload))

    cloud_replay = sub.add_parser(
        "cloud-replay", help="upload a match and start the Step Functions match clock (AWS)"
    )
    add_cloud_source(cloud_replay)
    cloud_replay.add_argument(
        "--speed", type=int, default=10, choices=range(1, 61), metavar="1-60", help="default 10"
    )
    cloud_replay.add_argument(
        "--no-upload", action="store_true", help="the match is already in the bucket"
    )
    cloud_replay.set_defaults(func=_cloud_errors(cmd_cloud_replay))

    tail = sub.add_parser("tail", help="print events from the Kinesis stream as they arrive (AWS)")
    tail.add_argument("--match", help="only this match id (default: every match on the stream)")
    tail.add_argument(
        "--from-start", action="store_true", help="read the last 24 h of the stream, not only new"
    )
    tail.add_argument(
        "--idle-exit",
        type=float,
        default=20.0,
        help="seconds without records after the final whistle before stopping (default 20)",
    )
    tail.set_defaults(func=_cloud_errors(cmd_tail))

    state = sub.add_parser("state", help="the match state the processor stored (AWS)")
    state.add_argument("--match", default=statsbomb.DEFAULT_MATCH_ID)
    state.add_argument(
        "--reset", action="store_true", help="delete the stored state of this match instead"
    )
    state.set_defaults(func=_cloud_errors(cmd_state))

    poison = sub.add_parser("poison", help="put one unreadable record on the stream (AWS)")
    poison.add_argument("--match", default=statsbomb.DEFAULT_MATCH_ID)
    poison.set_defaults(func=_cloud_errors(cmd_poison))

    sub.add_parser("dlq", help="show the processor's failed batches (AWS)").set_defaults(
        func=_cloud_errors(cmd_dlq)
    )
    sub.add_parser("shots", help="Athena: shots per team from the archive (AWS)").set_defaults(
        func=_cloud_errors(cmd_shots)
    )

    sub.add_parser("web-up", help="upload web/ to the fan page bucket (AWS)").set_defaults(
        func=_cloud_errors(cmd_web_up)
    )
    fan_url = sub.add_parser("fan-url", help="print the fan page link (AWS)")
    fan_url.add_argument("--match", default=statsbomb.DEFAULT_MATCH_ID)
    fan_url.set_defaults(func=_cloud_errors(cmd_fan_url))
    lat = sub.add_parser("latency", help="p50/p95/p99 of the processor lag metrics (AWS)")
    lat.add_argument("--minutes", type=int, default=120, help="window, default 120")
    lat.set_defaults(func=_cloud_errors(cmd_latency))
    sub.add_parser(
        "demo-page", help="write web/demo.json from the test fixture (needs requirements-dev)"
    ).set_defaults(func=cmd_demo_page)

    tracking = sub.add_parser("tracking", help="print synthetic tracking frames (25 a second)")
    tracking.add_argument("--match", default="load-01")
    tracking.add_argument("--seconds", type=float, default=1.0)
    tracking.add_argument("--seed", type=int, default=7)
    tracking.set_defaults(func=cmd_tracking)
    load_test = sub.add_parser("load-test", help="run the loadgen Lambda step by step (AWS)")
    load_test.add_argument("--steps", default="1,5,10,20,30,40,50", help="matches per step")
    load_test.add_argument("--seconds", type=int, default=60, help="seconds per step, 10-90")
    load_test.add_argument("--pause", type=float, default=20.0, help="seconds between steps")
    load_test.set_defaults(func=_cloud_errors(cmd_load_test))
    report = sub.add_parser("load-report", help="per-minute stream and consumer metrics (AWS)")
    report.add_argument("--minutes", type=int, default=15, help="window, default 15")
    report.set_defaults(func=_cloud_errors(cmd_load_report))
    cost = sub.add_parser("cost", help="Cost Explorer for one UTC day, $0.02 per run (AWS)")
    cost.add_argument("--day", help="YYYY-MM-DD, default yesterday")
    cost.set_defaults(func=_cloud_errors(cmd_cost))
    check = sub.add_parser(
        "commentary-check", help="AI commentary for the last stored goal of a match (AWS)"
    )
    check.add_argument("--match", default=statsbomb.DEFAULT_MATCH_ID)
    check.set_defaults(func=_cloud_errors(cmd_commentary_check))
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    # Player names such as "Stanišić" break the default Windows console encoding.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = build_parser().parse_args(argv)
    if getattr(args, "speed", 0) < 0:
        print("--speed must be 0 or positive", file=sys.stderr)
        return 2
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
