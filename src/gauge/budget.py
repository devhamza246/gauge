"""A hard daily spend cap for live LLM calls.

``wrap_anthropic(client, cap=SpendCap(0.02, ledger="spend.json"))`` checks every call *before* it is sent:
it reserves the call's worst-case cost (``max_tokens`` of output plus a generous estimate of the input) and
refuses the call with ``BudgetExceeded`` if that could take the day's spend over the cap. When the response
arrives, the reservation is replaced by the real cost.

The ledger is a small JSON file holding spend per UTC day and the reservations in flight. Every read and
write happens under an exclusive file lock, so several processes (say, a scheduler and a web dashboard) can
share one ledger and one cap; a restart does not reset it. A reservation left behind by a crashed process
expires after ``inflight_ttl_s`` and is booked as spent at its worst case, because the call may have been sent.
"""
from __future__ import annotations

import json
import os
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .pricing import cost_usd, price_for

try:  # POSIX
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore[assignment]
    import msvcrt

# Input estimate: one token per 3 characters overestimates real tokenisation for ordinary text, plus fixed
# overhead for message framing, so the reservation is an upper bound for normal prompts.
CHARS_PER_TOKEN = 3
OVERHEAD_TOKENS = 50


class BudgetExceeded(RuntimeError):
    """The call was not sent: it could have taken spend over the cap."""


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


def worst_case_cost(model: str, prompt: Any, max_tokens: int) -> float:
    if price_for(model) is None:
        raise BudgetExceeded(f"no price for model {model!r}: a spend cap cannot be enforced without one "
                             "(add it under `pricing:` in gauge.yml or to gauge.pricing)")
    text = prompt if isinstance(prompt, str) else json.dumps(prompt, default=_describe)
    input_tokens = len(text) // CHARS_PER_TOKEN + OVERHEAD_TOKENS
    if '"cache_control"' in text:  # writing to the prompt cache costs more than plain input
        return cost_usd(model, 0, int(max_tokens), cache_write_1h=input_tokens)
    return cost_usd(model, input_tokens, int(max_tokens))


def _describe(value: Any) -> Any:
    """JSON fallback: a Pydantic class passed as an output format is sent to the provider as its schema."""
    if isinstance(value, type) and hasattr(value, "model_json_schema"):
        return value.model_json_schema()
    return str(value)


@contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as handle:
        if fcntl is not None:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        else:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            else:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


class SpendCap:
    def __init__(self, daily_usd: float, ledger: str | Path | None = None, inflight_ttl_s: float = 600.0,
                 hold_back: float = 0.0):
        """``hold_back``: part of the day's money this user of the ledger may not touch, because another user of
        the same ledger (a scheduled run, say) needs it."""
        if daily_usd < 0:
            raise ValueError("daily_usd must be >= 0")
        self.daily_usd = float(daily_usd)
        self.limit_usd = max(0.0, self.daily_usd - hold_back)
        self.ledger = Path(ledger) if ledger else None
        self.inflight_ttl_s = inflight_ttl_s
        self._lock = threading.Lock()
        self._memory: dict[str, Any] = {}  # the state when there is no ledger file

    # -- state --------------------------------------------------------------------------------------
    @contextmanager
    def _state(self, write: bool = True) -> Iterator[dict[str, Any]]:
        with self._lock:
            if self.ledger is None:
                self._prune(self._memory)
                yield self._memory
                return
            with _file_lock(self.ledger.with_name(self.ledger.name + ".lock")):
                text = self.ledger.read_text(encoding="utf-8") if self.ledger.is_file() else ""
                data = json.loads(text) if text.strip() else {}
                self._prune(data)
                yield data
                if write:
                    tmp = self.ledger.with_name(self.ledger.name + ".tmp")
                    tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
                    os.replace(tmp, self.ledger)

    def _prune(self, data: dict[str, Any]) -> None:
        today = _today()
        month = today[:8] + "01"
        data["spend"] = {d: v for d, v in data.get("spend", {}).items() if d >= month}
        now = time.time()
        held, data["inflight"] = data.get("inflight", {}), {}
        for ticket, hold in held.items():
            if now - hold.get("at", 0) < self.inflight_ttl_s:
                data["inflight"][ticket] = hold
                continue
            day = datetime.fromtimestamp(hold.get("at", 0), timezone.utc).date().isoformat()
            if day >= month:
                data["spend"][day] = round(float(data["spend"].get(day, 0.0)) + float(hold["usd"]), 10)
        data["uses"] = {today: data.get("uses", {}).get(today, {})}

    @staticmethod
    def _committed(data: dict[str, Any]) -> tuple[float, float]:
        spent = float(data["spend"].get(_today(), 0.0))
        inflight = sum(float(v["usd"]) for v in data["inflight"].values())
        return spent, inflight

    # -- public -------------------------------------------------------------------------------------
    @property
    def spent_today(self) -> float:
        with self._state(write=False) as data:
            return self._committed(data)[0]

    @property
    def remaining(self) -> float:
        with self._state(write=False) as data:
            spent, inflight = self._committed(data)
            return max(0.0, self.limit_usd - spent - inflight)

    def reserve(self, amount: float) -> str:
        """Hold ``amount`` against today's cap; returns a ticket for ``settle``. Raises BudgetExceeded."""
        with self._state() as data:
            spent, inflight = self._committed(data)
            if spent + inflight + amount > self.limit_usd + 1e-12:
                raise BudgetExceeded(
                    f"daily cap ${self.limit_usd:.4f} reached: ${spent:.6f} spent today, "
                    f"${inflight:.6f} in flight, this call could cost up to ${amount:.6f}")
            ticket = uuid.uuid4().hex
            data["inflight"][ticket] = {"usd": float(amount), "at": time.time()}
            return ticket

    def settle(self, ticket: str, actual: float | None) -> None:
        """Replace a reservation with the real cost (``None``: unknown, keep the reserved worst case)."""
        with self._state() as data:
            held = data["inflight"].pop(ticket, None)
            if held is None:
                return  # expired earlier, and already booked at its worst case
            cost = float(held["usd"]) if actual is None else float(actual)
            today = _today()
            data["spend"][today] = round(float(data["spend"].get(today, 0.0)) + cost, 10)

    def claim(self, key: str, limit: int) -> int | None:
        """Count one use of ``key`` today if it has had fewer than ``limit``; returns the new count or None."""
        with self._state() as data:
            uses = data["uses"][_today()]
            if uses.get(key, 0) >= limit:
                return None
            uses[key] = uses.get(key, 0) + 1
            return uses[key]

    def secret(self) -> str:
        """A random value created once and kept in the ledger, for hashing visitor identifiers."""
        with self._state() as data:
            if "secret" not in data:
                data["secret"] = uuid.uuid4().hex
            return data["secret"]

    def uses(self, key: str) -> int:
        with self._state(write=False) as data:
            return int(data["uses"][_today()].get(key, 0))
