"""Run the live example suite on demand from the dashboard: no Streamlit imports, so it can be tested.

Two ways to run, following the demo rules:

* **shared allowance** - uses the server's key under the same hard daily spend cap as the scheduled run, with
  a per-visitor daily limit (visitors are told apart by a salted hash of their IP; the IP itself is never kept);
* **bring your own key** - the visitor's key is used for this run only. It is held in memory for the length of
  the run, never written to the ledger, a result, a trace or a log, and the run bypasses the shared cap
  (it spends the visitor's money, not the server's).

Neither mode saves the run to the database; the result is only shown to the visitor who started it.
"""
from __future__ import annotations

import hashlib
import importlib.util
import ipaddress
import os
import re
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path

from ..budget import SpendCap
from ..models import RunResult
from .service_status import report, state_of

SUITE = "support-bot-live"
KEY_PREFIX = "sk-ant-"
MIN_ALLOWANCE_USD = 0.0003   # about two calls' worst case: below this a shared run could not get started
DAILY_RUN_SHARE = 0.3        # of the shared cap, kept for the scheduled run so visitors cannot use it all up
_slots = threading.BoundedSemaphore(int(os.environ.get("GAUGE_LIVE_MAX_CONCURRENT", "2")))


@dataclass
class LiveConfig:
    cap: SpendCap
    server_key: str | None = None
    shared_runs_per_visitor: int = 2
    byok_runs_per_visitor: int = 20     # protects the server's CPU, not anyone's money

    @classmethod
    def from_env(cls) -> "LiveConfig":
        daily = float(os.environ.get("GAUGE_LIVE_DAILY_CAP_USD", "0.01"))
        cap = SpendCap(daily, hold_back=daily * DAILY_RUN_SHARE,
                       ledger=os.environ.get("GAUGE_LIVE_LEDGER", "live-spend.json"))
        return cls(cap=cap, server_key=os.environ.get("ANTHROPIC_API_KEY") or None,
                   shared_runs_per_visitor=int(os.environ.get("GAUGE_LIVE_RUNS_PER_VISITOR", "2")))


@dataclass
class Outcome:
    kind: str                    # ok | partial | limit | allowance | busy | bad_key | invalid_key | unavailable | error
    message: str = ""
    mode: str = ""               # "shared" or "byok"
    run: RunResult | None = None
    detail: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.kind in ("ok", "partial")


def examples_dir() -> Path | None:
    for candidate in (os.environ.get("GAUGE_EXAMPLES_DIR"), "/app/examples",
                      Path(__file__).resolve().parents[3] / "examples"):
        if candidate and (Path(candidate) / "support_live" / "gauge.yml").is_file():
            return Path(candidate)
    return None


def available() -> tuple[bool, str]:
    if examples_dir() is None:
        return False, "the live example is not installed in this deployment"
    if importlib.util.find_spec("anthropic") is None:
        return False, "the `anthropic` package is not installed (pip install 'gauge-eval[live]')"
    return True, ""


def _network(ip: str) -> str:
    """One home connection holds a whole IPv6 /64, so its addresses count as one visitor."""
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if address.version == 6:
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network((address, 64), strict=False))
    return str(address)


def visitor_id(cap: SpendCap, ip: str) -> str:
    """A salted hash: stable for the day's limits, not reversible without the ledger's secret."""
    return hashlib.sha256(f"{cap.secret()}:{_network(ip)}".encode()).hexdigest()[:16]


def valid_key_shape(key: str) -> bool:
    return key.startswith(KEY_PREFIX) and 20 <= len(key) <= 300 and key.isprintable() and not any(c.isspace() for c in key)


def _scrub(run: RunResult, secret: str | None) -> None:
    if not secret:
        return
    for case in run.cases:
        if case.error:
            case.error = case.error.replace(secret, "[your key]")
        for call in case.calls:
            if call.error:
                call.error = call.error.replace(secret, "[your key]")


_API_ERROR = re.compile(r"\w+: (?:Error code: )?(\d{3})\b")   # "AuthenticationError: 401 invalid x-api-key (...)"


def report_claude(run: RunResult) -> str | None:
    """Tell homelab whether Claude still accepts the server's own key, and return what was told.
    Never call this for a run on a visitor's key."""
    state = None
    for case in run.cases:
        if case.error_kind == "app":
            code = _API_ERROR.match(case.error or "")
            problem = state_of(int(code[1]), case.error or "") if code else None
            if problem:   # wins over answers: credit can run out halfway
                state = problem
                break
        elif case.error_kind != "budget":
            state = "ok"
    report("claude", state)
    return state


def run_live(cfg: LiveConfig, ip: str, byok_key: str | None = None) -> Outcome:
    mode = "byok" if byok_key else "shared"
    ok, why = available()
    if not ok:
        return Outcome("unavailable", why, mode)
    if byok_key:
        byok_key = byok_key.strip()
        if not valid_key_shape(byok_key):
            return Outcome("invalid_key", "That does not look like an Anthropic API key (it should start with "
                           f"{KEY_PREFIX}). Nothing was sent anywhere.", mode)
    elif not cfg.server_key:
        return Outcome("unavailable", "The shared allowance is switched off on this server; paste your own key "
                       "to run live.", mode)

    if not _slots.acquire(blocking=False):
        return Outcome("busy", "A few other visitors are running the suite right now. Try again in a minute.", mode)
    try:
        who = visitor_id(cfg.cap, ip)
        if byok_key:
            if cfg.cap.claim(f"b:{who}", cfg.byok_runs_per_visitor) is None:
                return Outcome("limit", f"You have used today's {cfg.byok_runs_per_visitor} runs from this "
                               "connection. Try again tomorrow (UTC).", mode)
        else:
            if cfg.cap.remaining < MIN_ALLOWANCE_USD:
                return Outcome("allowance", "Today's shared allowance is used up (it resets at 00:00 UTC). Paste "
                               "your own key to run now, or look at the recorded runs above.", mode,
                               detail={"spent": cfg.cap.spent_today})
            if cfg.cap.claim(f"s:{who}", cfg.shared_runs_per_visitor) is None:
                return Outcome("limit", f"You have used today's {cfg.shared_runs_per_visitor} free live runs. "
                               "Paste your own key to run more, or come back tomorrow (UTC).", mode)
        return _run(cfg, mode, byok_key or cfg.server_key or "", capped=not byok_key)
    finally:
        _slots.release()


def _run(cfg: LiveConfig, mode: str, key: str, capped: bool) -> Outcome:
    directory = examples_dir()
    assert directory is not None
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))
    import anthropic
    from support_live.app import use_client

    from ..runner import run_suite
    from ..tracing import wrap_anthropic

    client = wrap_anthropic(anthropic.Anthropic(api_key=key, max_retries=1, timeout=30.0),
                            cap=cfg.cap if capped else None)
    try:
        with use_client(client):
            run = run_suite(directory / "support_live" / "gauge.yml")
    except Exception as exc:
        return Outcome("error", f"The run failed: {type(exc).__name__}. Nothing was saved.", mode)
    finally:
        del client
    run.source = "visitor-run"
    _scrub(run, None if capped else key)
    key_state = report_claude(run) if capped else None
    errors = [c for c in run.cases if c.error_kind == "app"]
    if errors and len(errors) == len(run.cases):
        if key_state:   # the server's key, credit or model: nothing the visitor did, and nothing they can fix
            return Outcome("unavailable", "The free live runs are not working right now. The problem is on this "
                           "server. Paste your own key to run now.", mode)
        text = " ".join(c.error or "" for c in errors).lower()
        if "authentication" in text or "401" in text or "x-api-key" in text:
            return Outcome("bad_key", "Anthropic rejected that key. Check it is a valid, active API key.", mode)
        return Outcome("error", "Every case failed before it could be scored: " + (errors[0].error or "")[:160], mode)
    stopped = [c for c in run.cases if c.error_kind == "budget"]
    if stopped:
        done = len(run.cases) - len(stopped)
        return Outcome("partial", f"The shared allowance ran out after {done} of {len(run.cases)} cases, so the "
                       "rest were not run. Paste your own key to run all of them.", mode, run,
                       {"not_run": len(stopped)})
    return Outcome("ok", "", mode, run)
