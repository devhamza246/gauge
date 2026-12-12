"""A hard daily spend cap for live LLM calls.

``wrap_anthropic(client, cap=SpendCap(0.02, ledger="spend.json"))`` checks every call *before* it is sent:
it reserves the call's worst-case cost (``max_tokens`` of output plus a generous estimate of the input) and
refuses the call with ``BudgetExceeded`` if that could take the day's spend over the cap. When the response
arrives, the reservation is replaced by the real cost. Spend is kept per UTC day in a small JSON ledger, so
restarting the process does not reset it. One process should use a ledger at a time.
"""
from __future__ import annotations

import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .pricing import cost_usd, price_for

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
    text = prompt if isinstance(prompt, str) else json.dumps(prompt, default=str)
    input_tokens = len(text) // CHARS_PER_TOKEN + OVERHEAD_TOKENS
    return cost_usd(model, input_tokens, int(max_tokens))


class SpendCap:
    def __init__(self, daily_usd: float, ledger: str | Path | None = None):
        if daily_usd < 0:
            raise ValueError("daily_usd must be >= 0")
        self.daily_usd = float(daily_usd)
        self.ledger = Path(ledger) if ledger else None
        self._lock = threading.Lock()
        self._day = _today()
        self._spent = 0.0       # settled spend today
        self._reserved = 0.0    # calls in flight
        self._extra: dict[str, Any] = {}
        self._load()

    # -- ledger -------------------------------------------------------------------------------------
    def _load(self) -> None:
        if not self.ledger or not self.ledger.is_file():
            return
        data = json.loads(self.ledger.read_text(encoding="utf-8") or "{}")
        self._spent = float(data.get("spend", {}).get(self._day, 0.0))
        self._extra = {k: v for k, v in data.items() if k != "spend"}

    def _save(self) -> None:
        if not self.ledger:
            return
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        data = json.loads(self.ledger.read_text(encoding="utf-8") or "{}") if self.ledger.is_file() else {}
        spend = {d: v for d, v in data.get("spend", {}).items() if d >= self._day[:8] + "01"}  # keep this month
        spend[self._day] = round(self._spent, 8)
        data.update(self._extra)
        data["spend"] = spend
        tmp = self.ledger.with_suffix(self.ledger.suffix + ".tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.ledger)

    def _roll_day(self) -> None:
        today = _today()
        if today != self._day:
            self._day, self._spent = today, 0.0

    # -- public -------------------------------------------------------------------------------------
    @property
    def spent_today(self) -> float:
        with self._lock:
            self._roll_day()
            return self._spent

    @property
    def remaining(self) -> float:
        with self._lock:
            self._roll_day()
            return max(0.0, self.daily_usd - self._spent - self._reserved)

    def reserve(self, amount: float) -> float:
        with self._lock:
            self._roll_day()
            if self._spent + self._reserved + amount > self.daily_usd + 1e-12:
                raise BudgetExceeded(
                    f"daily cap ${self.daily_usd:.4f} reached: ${self._spent:.6f} spent today, "
                    f"${self._reserved:.6f} in flight, this call could cost up to ${amount:.6f}")
            self._reserved += amount
            return amount

    def settle(self, reserved: float, actual: float) -> None:
        with self._lock:
            self._roll_day()
            self._reserved = max(0.0, self._reserved - reserved)
            self._spent += actual
            self._save()

    def note(self, key: str, value: Any) -> None:
        """Store a small extra value in the ledger (e.g. the date of the last scheduled run)."""
        with self._lock:
            self._extra[key] = value
            self._save()

    def get(self, key: str, default: Any = None) -> Any:
        return self._extra.get(key, default)
