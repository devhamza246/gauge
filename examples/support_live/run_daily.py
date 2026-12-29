"""Run the live suite once a day and upload the result to a Gauge server.

    python run_daily.py            # loop forever: run now if today has no run yet, then daily at GAUGE_LIVE_AT
    python run_daily.py --once     # one run (still under the daily cap), then exit

Environment: GAUGE_SERVER and GAUGE_TOKEN (upload target), GAUGE_LIVE_AT (UTC "HH:MM", default 05:17),
GAUGE_LIVE_STATE (default live-state.json), plus the variables app.py reads for the key and the cap.
A crashed or all-error run is retried up to 4 times a day. A finished run is saved before it is uploaded, so if the
server is down the upload is retried (also after a restart) without paying for the run again.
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
from gauge.models import RunResult  # noqa: E402
from gauge.runner import run_suite  # noqa: E402
from gauge.server.live import report_claude  # noqa: E402


MAX_ATTEMPTS = 4          # paid runs per day, all under the same daily cap
UPLOAD_RETRY_S = 900.0
KEEP_PENDING_DAYS = 7


def _state_path() -> Path:
    return Path(os.environ.get("GAUGE_LIVE_STATE", "live-state.json"))


def _today_state(day: str) -> dict:
    path = _state_path()
    state = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    return state if state.get("last_run") == day else {}


def _attempts(day: str) -> int:
    state = _today_state(day)
    return state.get("attempts", MAX_ATTEMPTS) if state else 0  # a state file from before retries: done


def _needs_run(day: str) -> bool:
    return _today_state(day).get("outcome") in (None, "error", "crashed") and _attempts(day) < MAX_ATTEMPTS


def _mark_run(day: str, outcome: str, attempts: int) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"last_run": day, "outcome": outcome, "attempts": attempts}), encoding="utf-8")


def _pending_path(day: str) -> Path:
    return _state_path().with_name(f"live-pending-{day}.json")


def _pending_days() -> list[str]:
    return sorted(p.stem.removeprefix("live-pending-") for p in _state_path().parent.glob("live-pending-*.json"))


def _upload(day: str) -> bool:
    """Upload a saved run and forget it once the server has it."""
    path = _pending_path(day)
    run = RunResult.model_validate_json(path.read_text(encoding="utf-8"))
    run_id = _push(run, os.environ.get("GAUGE_SERVER"), os.environ.get("GAUGE_TOKEN"))
    if run_id:
        path.unlink()
        print(f"uploaded run {run_id}", flush=True)
    return bool(run_id)


def run_once() -> int:
    day = datetime.now(timezone.utc).date().isoformat()
    attempt = _attempts(day) % MAX_ATTEMPTS + 1
    run = run_suite(HERE / "gauge.yml")
    run.branch, run.message, run.environment = "main", f"daily live run {day} (claude-haiku-5-5)", "server"
    _print_summary(run)
    report_claude(run)
    stopped = [c.case_id for c in run.cases if c.error_kind == "budget"]
    errors = [c for c in run.cases if c.error_kind == "app"]
    for case in errors[:5]:
        print(f"  error {case.case_id}: {case.error}", flush=True)
    if stopped:
        print(f"spend cap reached: {len(stopped)} case(s) not run; this run is not uploaded", flush=True)
        _mark_run(day, "capped", attempt)
        return 1
    if len(errors) == len(run.cases):
        print("every case failed with an error (key or network?); not uploaded", flush=True)
        _mark_run(day, "error", attempt)
        return 1
    if not os.environ.get("GAUGE_SERVER"):
        print("not uploaded (GAUGE_SERVER not set)", flush=True)
        _mark_run(day, "not-uploaded", attempt)
        return 0
    _state_path().parent.mkdir(parents=True, exist_ok=True)
    _pending_path(day).write_text(run.model_dump_json(), encoding="utf-8")
    uploaded = _upload(day)
    if not uploaded:
        print(f"upload failed; the run is kept in {_pending_path(day)}", flush=True)
    _mark_run(day, "uploaded" if uploaded else "not-uploaded", attempt)
    return 0


def _next_slot(now: datetime, at: str) -> datetime:
    hour, minute = (int(x) for x in at.split(":"))
    slot = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    return slot if slot > now else slot + timedelta(days=1)


def loop() -> None:
    at = os.environ.get("GAUGE_LIVE_AT", "05:17")
    while True:
        now = datetime.now(timezone.utc)
        day = now.date().isoformat()
        for old in _pending_days():
            if old < (now.date() - timedelta(days=KEEP_PENDING_DAYS)).isoformat():
                print(f"giving up on uploading the run of {old}", flush=True)
                _pending_path(old).unlink()
            elif _upload(old) and old == day:
                _mark_run(day, "uploaded", _attempts(day))
        if _needs_run(day):
            attempt = _attempts(day) + 1
            try:
                run_once()
            except Exception as exc:  # keep the scheduler alive
                print(f"live run failed: {type(exc).__name__}: {exc}", flush=True)
                _mark_run(day, "crashed", attempt)
        if _needs_run(day) or _pending_days():
            delay = 300.0 * 2 ** _attempts(day) if _needs_run(day) else UPLOAD_RETRY_S
            print(f"trying again in {delay / 60:.0f} min", flush=True)
            time.sleep(delay)
            continue
        wake = _next_slot(datetime.now(timezone.utc), at)
        print(f"next live run at {wake.isoformat()}", flush=True)
        time.sleep(max(60.0, (wake - datetime.now(timezone.utc)).total_seconds()))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    sys.exit(run_once() if args.once else loop())
