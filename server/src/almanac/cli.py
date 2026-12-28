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
"""

import argparse
import asyncio
import json
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx

from . import area
from .collector import poll_once
from .config import get_settings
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
    args = parser.parse_args(argv)

    upgrade_to_head()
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
