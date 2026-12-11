"""Refresh the previous month's sales and registrations through the deployed API."""

import base64
import calendar
import json
import os
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


KST = timezone(timedelta(hours=9))
BASE_URL = "https://mas-market-shares.onrender.com"
SOURCES = {"sales": "/api/dashboard/sync", "registrations": "/api/registrations/sync"}


class SyncError(Exception):
    pass


def target_dates(month="", now=None):
    if month:
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
            raise SyncError("TARGET_MONTH must use YYYY-MM format")
        year, month_number = map(int, month.split("-"))
        if year < 1:
            raise SyncError("TARGET_MONTH must have a valid year")
    else:
        today = (now or datetime.now(KST)).astimezone(KST).date()
        year, month_number = today.year, today.month - 1
        if month_number == 0:
            year, month_number = year - 1, 12
    last_day = calendar.monthrange(year, month_number)[1]
    return f"{year:04d}{month_number:02d}01", f"{year:04d}{month_number:02d}{last_day:02d}"


def fetch_step(source, start, end, password, force):
    query = urlencode({"startDate": start, "endDate": end, "category": "",
                       "step": "true", "force": str(force).lower()})
    token = base64.b64encode(f"mas:{password}".encode()).decode()
    request = Request(f"{BASE_URL}{SOURCES[source]}?{query}", data=b"",
                      headers={"Authorization": f"Basic {token}",
                               "Accept": "application/json"}, method="POST")
    for attempt in range(3):
        try:
            with urlopen(request, timeout=180) as response:
                state = json.load(response)
            if not isinstance(state, dict) or not isinstance(state.get("complete"), bool):
                raise SyncError(f"{source}: invalid sync response")
            return state
        except HTTPError as exc:
            if exc.code == 429:
                raise SyncError(f"{source}: daily API limit reached; rerun manually after reset") from exc
            if exc.code == 401:
                raise SyncError(f"{source}: MAS_PASSWORD is invalid or missing") from exc
            if exc.code < 500 or attempt == 2:
                raise SyncError(f"{source}: HTTP {exc.code}") from exc
        except (URLError, TimeoutError, OSError) as exc:
            if attempt == 2:
                raise SyncError(f"{source}: network request failed") from exc
        time.sleep(2 ** attempt)
    raise SyncError(f"{source}: request failed")


def sync_source(source, start, end, password):
    first_step = True
    for _ in range(1000):
        state = fetch_step(source, start, end, password, force=first_step)
        first_step = False
        print(f"{source}: {state.get('progress', '')}", flush=True)
        if state["complete"]:
            return
    raise SyncError(f"{source}: exceeded 1000 page steps")


def main():
    password = os.environ.get("MAS_PASSWORD", "")
    if not password:
        raise SyncError("MAS_PASSWORD GitHub Actions secret is not configured")
    source = os.environ.get("SYNC_SOURCE", "all") or "all"
    if source not in ("all", *SOURCES):
        raise SyncError("SYNC_SOURCE must be all, sales, or registrations")
    start, end = target_dates(os.environ.get("TARGET_MONTH", ""))
    print(f"Monthly MAS sync: {start}~{end}; source={source}", flush=True)
    for selected in (SOURCES if source == "all" else (source,)):
        sync_source(selected, start, end, password)


if __name__ == "__main__":
    try:
        main()
    except SyncError as exc:
        print(f"Sync failed: {exc}", file=sys.stderr)
        sys.exit(1)
