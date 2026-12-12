"""Run the live suite once a day and upload the result to a Gauge server.

    python run_daily.py            # loop forever: run now if today has no run yet, then daily at GAUGE_LIVE_AT
    python run_daily.py --once     # one run (still under the daily cap), then exit

Environment: GAUGE_SERVER and GAUGE_TOKEN (upload target), GAUGE_LIVE_AT (UTC "HH:MM", default 05:17),
GAUGE_LIVE_STATE (default live-state.json), plus the variables app.py reads for the key and the cap.
A run that the cap cut short is not uploaded, so the dashboard never shows a partial run as a quality drop.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent)]  # makes `support_live` and `support_bot` importable

from gauge.cli import _print_summary, _push  # noqa: E402
from gauge.runner import run_suite  # noqa: E402


def _state_path() -> Path:
    return Path(os.environ.get("GAUGE_LIVE_STATE", "live-state.json"))


def _last_run_day() -> str | None:
    path = _state_path()
    return json.loads(path.read_text(encoding="utf-8")).get("last_run") if path.is_file() else None


def _mark_run(day: str, outcome: str) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"last_run": day, "outcome": outcome}), encoding="utf-8")


def run_once() -> int:
    day = datetime.now(timezone.utc).date().isoformat()
    run = run_suite(HERE / "gauge.yml")
    run.branch, run.message, run.environment = "main", f"daily live run {day} (claude-haiku-5-5)", "server"
    _print_summary(run)
    stopped = [c.case_id for c in run.cases if c.error_kind == "budget"]
    errors = [c for c in run.cases if c.error_kind == "app"]
    for case in errors[:5]:
        print(f"  error {case.case_id}: {case.error}", flush=True)
    if stopped:
        print(f"spend cap reached: {len(stopped)} case(s) not run; this run is not uploaded", flush=True)
        _mark_run(day, "capped")
        return 1
    if len(errors) == len(run.cases):
        print("every case failed with an error (key or network?); not uploaded", flush=True)
        _mark_run(day, "error")
        return 1
    run_id = _push(run, os.environ.get("GAUGE_SERVER"), os.environ.get("GAUGE_TOKEN"))
    print(f"uploaded run {run_id}" if run_id else "not uploaded (GAUGE_SERVER not set or upload failed)", flush=True)
    _mark_run(day, "uploaded" if run_id else "not-uploaded")
    return 0


def _next_slot(now: datetime, at: str) -> datetime:
    hour, minute = (int(x) for x in at.split(":"))
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return slot if slot > now else slot + timedelta(days=1)


def loop() -> None:
    at = os.environ.get("GAUGE_LIVE_AT", "05:17")
    while True:
        now = datetime.now(timezone.utc)
        if _last_run_day() != now.date().isoformat():
            try:
                run_once()
            except Exception as exc:  # keep the scheduler alive; the next day tries again
                print(f"live run failed: {type(exc).__name__}: {exc}", flush=True)
                _mark_run(now.date().isoformat(), "crashed")
        wake = _next_slot(datetime.now(timezone.utc), at)
        print(f"next live run at {wake.isoformat()}", flush=True)
        time.sleep(max(60.0, (wake - datetime.now(timezone.utc)).total_seconds()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    sys.exit(run_once() if args.once else loop())
