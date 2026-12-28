"""Command line: ``python -m almanac.cli <command>``.

import-ha FILE --map MAP   load Home Assistant hourly statistics from an export file
                 (idempotent); MAP names which statistic is which value
                 (docs/import-map.example.json)
poll-once        read the gateway once and store the reading (ALMANAC_GATEWAY_URL)
area-history load [--from YYYY-MM-DD] [--to YYYY-MM-DD]
                 load NOAA daily summaries for the area stations (idempotent; default
                 ALMANAC_AREA_START to today)
area-history refresh   fetch the last ALMANAC_AREA_REFRESH_DAYS days again (recent days lag)
area-history status    what the area history holds
readings blank --from TIME --to TIME [--values out_temp,wind_gust] [--yes]
                 take false readings out between two times (local, both included) and make the
                 5-minute rows, daily rows, records and night score of those days again; without
                 --yes it only shows what would change
readings list    what is blanked by hand, with the id for undo
readings undo ID [--yes]   put one blanking back exactly as it was
"""

import argparse
import asyncio
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from . import area, repair
from .collector import poll_once
from .config import Settings, get_settings
from .db import read_conn, write_conn
from .importer import import_statistics, load_file, load_map
from .migrate import upgrade_to_head


async def _poll() -> int:
    settings = get_settings()
    if not settings.gateway_url:
        print("ALMANAC_GATEWAY_URL is not set", file=sys.stderr)
        return 2
    async with httpx.AsyncClient(timeout=settings.gateway_timeout) as client:
        stored = await poll_once(client, settings)
    print(json.dumps({"ts": stored.ts, "values": stored.values, "flags": stored.flags}, indent=1))
    return 0


def _area(action: str, start: date | None, end: date | None) -> int:
    settings = get_settings()
    if not settings.area_primary:
        print("ALMANAC_AREA_PRIMARY is not set: no area history", file=sys.stderr)
        return 2
    today = datetime.now(settings.zone).date()
    if action != "status":
        if action == "refresh":
            start = start or today - timedelta(days=settings.area_refresh_days)
        start, end = start or settings.area_start, end or today
        result = asyncio.run(area.load(settings, start, end))
        print(f"area history {action}: {result.requests} requests, {result.rows} rows")
        for station, rows in result.per_station.items():
            print(f"  {station} {area.station_name(settings, station)}: {rows} rows")
    with read_conn() as conn:
        print(json.dumps(area.summary(conn, settings), indent=1))
    return 0


class _TrialRun(Exception):
    """Rolls the write transaction back once the outcome is known."""


def _when(ts: int, settings: Settings) -> str:
    return datetime.fromtimestamp(ts, settings.zone).strftime("%Y-%m-%d %H:%M:%S")


def _readings(args: argparse.Namespace) -> int:
    settings = get_settings()
    if args.action == "list":
        with read_conn() as conn:
            found = repair.blankings(conn)
        for b in found:
            print(
                f"{b['id']}: {b['readings']} readings, {_when(b['from'], settings)} to "
                f"{_when(b['to'], settings)}: {', '.join(b['values'])}"
            )
        if not found:
            print("nothing is blanked by hand")
        return 0
    result: dict[str, Any] = {}
    try:
        with write_conn() as conn:
            if args.action == "undo":
                result = repair.undo(conn, settings, args.id)
            else:
                start, end = (
                    int((t if t.tzinfo else t.replace(tzinfo=settings.zone)).timestamp())
                    for t in (args.start, args.end)
                )
                fields = [v.strip() for v in args.values.split(",")] if args.values else None
                result = repair.blank(conn, settings, start, end, fields)
            if not args.yes:
                raise _TrialRun
    except _TrialRun:
        pass
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if not result["readings"]:
        print("no readings with these values between the two times: nothing to do")
        return 1
    print(f"{result['readings']} readings to {'put back' if args.action == 'undo' else 'blank'}")
    for name, (n, low, high) in result.get("values", {}).items():
        print(f"  {name}: {n} values, {low:g} to {high:g}")
    print("days and nights that change:" if result["changes"] else "no day or night changes")
    for what, old, new in result["changes"]:
        print(f"  {what}: {'-' if old is None else old} -> {'-' if new is None else new}")
    if not args.yes:
        print("NOTHING CHANGED YET: run it again with --yes to do it")
    elif args.action == "blank":
        print(f"done; to put it back: readings undo {result['id']} --yes")
    else:
        print("done")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="almanac")
    sub = parser.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import-ha", help="import Home Assistant hourly statistics")
    imp.add_argument("file", type=Path)
    imp.add_argument("--map", dest="map_file", type=Path, required=True)
    sub.add_parser("poll-once", help="read the gateway once and store the reading")
    ah = sub.add_parser("area-history", help="load or refresh the NOAA area history")
    ah.add_argument("action", choices=["load", "refresh", "status"])
    ah.add_argument("--from", dest="start", type=date.fromisoformat)
    ah.add_argument("--to", dest="end", type=date.fromisoformat)
    rd = sub.add_parser("readings", help="take false readings out of the record, or back in")
    rda = rd.add_subparsers(dest="action", required=True)
    bl = rda.add_parser("blank", help="blank values between two times and rebuild those days")
    bl.add_argument("--from", dest="start", type=datetime.fromisoformat, required=True)
    bl.add_argument("--to", dest="end", type=datetime.fromisoformat, required=True)
    bl.add_argument(
        "--values", help="comma separated value names; default: all but the rain amounts"
    )
    rda.add_parser("list", help="what is blanked by hand")
    un = rda.add_parser("undo", help="put one blanking back")
    un.add_argument("id")
    for p in (bl, un):
        p.add_argument("--yes", action="store_true", help="do it; without this it only shows")
    args = parser.parse_args(argv)

    upgrade_to_head()
    if args.command == "readings":
        return _readings(args)
    if args.command == "area-history":
        return _area(args.action, args.start, args.end)
    if args.command == "import-ha":
        data = load_file(args.file)
        stat_map = load_map(args.map_file)
        with write_conn() as conn:
            result = import_statistics(conn, data, get_settings(), stat_map)
        print(
            f"imported {result.hours} hours over {len(result.days)} days "
            f"({result.skipped_hours} hours skipped)"
        )
        for sid, why in result.series_ignored.items():
            print(f"ignored {sid}: {why}")
        return 0
    return asyncio.run(_poll())


if __name__ == "__main__":
    sys.exit(main())
