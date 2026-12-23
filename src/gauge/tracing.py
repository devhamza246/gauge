"""Capture every LLM call made while one dataset case runs.

Three ways to record a call:

* ``@observe(model="...")``      decorator for your own LLM function (tokens estimated unless returned)
* ``wrap_anthropic(client)`` /   proxies that record real token usage automatically, for sync and async
  ``wrap_openai(client)``         clients, streamed or not
* ``record_call(...)``           explicit, for any other provider or a local model
"""
from __future__ import annotations

import contextvars
import functools
import inspect
import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

from .budget import BudgetExceeded, SpendCap, worst_case_cost
from .models import LLMCall
from .pricing import cost_usd

_current: contextvars.ContextVar[list[LLMCall] | None] = contextvars.ContextVar("gauge_calls", default=None)


@contextmanager
def capture() -> Iterator[list[LLMCall]]:
    """Collect calls made inside the block (and inside threads that copy the context)."""
    calls: list[LLMCall] = []
    token = _current.set(calls)
    try:
        yield calls
    finally:
        _current.reset(token)


class UntrackedCall(RuntimeError):
    """This part of a capped client is not covered by the spend cap, so it is refused rather than left uncapped."""


class CaseCancelled(RuntimeError):
    """The case already timed out: its app may not send further calls."""


_cancelled: contextvars.ContextVar[threading.Event | None] = contextvars.ContextVar("gauge_cancelled", default=None)


@contextmanager
def cancel_scope(event: threading.Event) -> Iterator[None]:
    """Wrapped clients used in this context stop sending calls once ``event`` is set."""
    token = _cancelled.set(event)
    try:
        yield
    finally:
        _cancelled.reset(token)


def _check_cancelled() -> None:
    event = _cancelled.get()
    if event is not None and event.is_set():
        raise CaseCancelled("the case timed out, so this call was not sent")


def record_call(*, model: str, prompt: Any = None, output: Any = None, input_tokens: int = 0,
                output_tokens: int = 0, latency_ms: float = 0.0, purpose: str = "app",
                error: str | None = None, cost: float | None = None, cache_write_tokens: int = 0,
                cache_write_1h_tokens: int = 0, cache_read_tokens: int = 0) -> LLMCall:
    """``input_tokens`` excludes cached tokens; ``cache_write_tokens`` are 5-minute writes."""
    call = LLMCall(
        model=model, prompt=prompt, output=output, input_tokens=int(input_tokens or 0),
        output_tokens=int(output_tokens or 0), latency_ms=float(latency_ms), purpose=purpose, error=error,
        cache_write_tokens=cache_write_tokens + cache_write_1h_tokens, cache_read_tokens=cache_read_tokens,
        cost_usd=cost if cost is not None else cost_usd(
            model, int(input_tokens or 0), int(output_tokens or 0), cache_write=cache_write_tokens,
            cache_write_1h=cache_write_1h_tokens, cache_read=cache_read_tokens),
    )
    calls = _current.get()
    if calls is not None:
        calls.append(call)
    return call


def estimate_tokens(value: Any) -> int:
    """Rough fallback (about 4 characters per token) used only when a provider reports no usage."""
    return max(1, len(str(value)) // 4) if value not in (None, "") else 0


def observe(model: str = "unknown", *, purpose: str = "app") -> Callable:
    """Decorator. If the function returns ``(output, {"input_tokens": n, "output_tokens": m})`` the
    usage is recorded; otherwise tokens are estimated from the text."""
    def record(result: Any, error: str | None, start: float, args: tuple, kwargs: dict[str, Any]) -> None:
        usage: dict[str, Any] = {}
        output = result
        if isinstance(result, tuple) and len(result) == 2 and isinstance(result[1], dict):
            output, usage = result
        prompt = args[0] if args else kwargs
        record_call(
            model=model, prompt=prompt, output=output,
            input_tokens=usage.get("input_tokens") or estimate_tokens(prompt),
            output_tokens=usage.get("output_tokens") or estimate_tokens(output),
            latency_ms=(time.perf_counter() - start) * 1000, purpose=purpose, error=error)

    def deco(fn: Callable) -> Callable:
        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def inner_async(*args: Any, **kwargs: Any) -> Any:
                start = time.perf_counter()
                error = None
                result: Any = None
                try:
                    result = await fn(*args, **kwargs)
                    return result
                except Exception as exc:
                    error = f"{type(exc).__name__}: {exc}"
                    raise
                finally:
                    record(result, error, start, args, kwargs)
            return inner_async

        @functools.wraps(fn)
        def inner(*args: Any, **kwargs: Any) -> Any:
            start = time.perf_counter()
            error = None
            result: Any = None
            try:
                result = fn(*args, **kwargs)
                return result
            except Exception as exc:  # recorded, then re-raised
                error = f"{type(exc).__name__}: {exc}"
                raise
            finally:
                record(result, error, start, args, kwargs)
        return inner
    return deco


# What a capped client may still expose untouched: settings, and calls that cost nothing.
_FREE = {"api_key", "auth_token", "base_url", "close", "count_tokens", "default_headers", "is_closed", "max_retries",
         "models", "organization", "project", "timeout"}


class _Proxy:
    """Forwards to ``target`` except for the patched names. ``guarded`` (a spend cap is set) refuses every other
    callable or resource, so no route around the cap exists."""

    def __init__(self, target: Any, patched: dict[str, Any], guarded: bool = False):
        object.__setattr__(self, "_target", target)
        object.__setattr__(self, "_patched", patched)
        object.__setattr__(self, "_guarded", guarded)

    def __getattr__(self, name: str) -> Any:
        patched = object.__getattribute__(self, "_patched")
        if name in patched:
            return patched[name]
        value = getattr(object.__getattribute__(self, "_target"), name)
        if (object.__getattribute__(self, "_guarded") and not name.startswith("_") and name not in _FREE
                and (callable(value) or hasattr(value, "__dict__"))):
            raise UntrackedCall(f"`{name}` is not covered by the spend cap, so it is refused on a capped client; "
                                "use messages.create, messages.stream or chat.completions.create")
        return value


def _wrap_namespace(obj: Any, name: str, cap: "SpendCap | None" = None) -> Any:
    patched: dict[str, Callable] = {}
    if name == "messages":
        if hasattr(obj, "create"):
            patched["create"] = _traced(obj.create, ANTHROPIC, cap)
        if hasattr(obj, "stream"):
            patched["stream"] = _traced_stream_manager(obj.stream, ANTHROPIC, cap)
    if name == "completions" and hasattr(obj, "create"):
        patched["create"] = _traced(obj.create, OPENAI, cap)
    if hasattr(obj, "parse"):  # structured output: does not go through `create`
        patched["parse"] = _traced(obj.parse, ANTHROPIC if name == "messages" else OPENAI, cap)
    return _Proxy(obj, patched, guarded=cap is not None)


def _rewrapped(client: Any, wrap: Callable[[Any], Any]) -> dict[str, Any]:
    """``with_options`` and ``copy`` return a new client, which must stay traced and capped."""
    def again(method: Callable) -> Callable:
        return functools.wraps(method)(lambda *args, **kwargs: wrap(method(*args, **kwargs)))
    return {name: again(getattr(client, name)) for name in ("with_options", "copy") if hasattr(client, name)}


# Request fields that count towards input tokens.
_BILLED_AS_INPUT = {"system", "messages", "tools", "functions", "output_config", "output_format", "response_format"}


class _Reservation:
    """A worst-case cost held against a SpendCap until the call's real cost is known."""

    def __init__(self, cap: "SpendCap | None", kwargs: dict[str, Any]):
        self.cap, self.ticket, self.open = cap, "", cap is not None
        if cap is None:
            return
        model = kwargs.get("model", "unknown")
        max_tokens = kwargs.get("max_tokens") or kwargs.get("max_completion_tokens")
        if not max_tokens:
            raise BudgetExceeded("a capped call must set max_tokens, so its worst-case cost is known")
        sent = {k: v for k, v in kwargs.items() if k in _BILLED_AS_INPUT}
        self.ticket = cap.reserve(worst_case_cost(model, sent, max_tokens * (kwargs.get("n") or 1)))

    def settle(self, actual: float | None) -> None:
        """Replace the reservation with the real cost. Unknown (failed call): keep the worst case."""
        if self.open:
            self.open = False
            self.cap.settle(self.ticket, actual)


class _Accumulator:
    """Collects text and token usage from a stream of events, then records one call when the stream ends."""

    def __init__(self, provider: "_ProviderShape", model: str, prompt: Any, start: float,
                 reservation: _Reservation | None = None):
        self.provider, self.model, self.prompt, self.start = provider, model, prompt, start
        self.reservation = reservation or _Reservation(None, {})
        self.text: list[str] = []
        self.input_tokens = 0
        self.output_tokens = 0
        self.cache: dict[str, int] = {}
        self.done = False

    def feed(self, event: Any) -> None:
        self.provider.feed(self, event)

    def finish(self, error: str | None = None, final: Any = None) -> None:
        if self.done:
            return
        self.done = True
        if final is not None:  # a complete message snapshot is better than what we saw
            self.input_tokens, self.output_tokens = self.provider.usage(final)
            self.cache = _cache_tokens(final)
            self.text = [self.provider.text(final)]
            self.model = getattr(final, "model", None) or self.model
        output = "".join(self.text)
        call = record_call(model=self.model, prompt=self.prompt, output=output, error=error,
                           input_tokens=self.input_tokens or (estimate_tokens(self.prompt) if output else 0),
                           output_tokens=self.output_tokens or estimate_tokens(output),
                           latency_ms=(time.perf_counter() - self.start) * 1000, **self.cache)
        # Usage reported by the provider is exact; without it (or after an error) keep the worst case.
        exact = bool(self.input_tokens and self.output_tokens) and error is None
        self.reservation.settle(call.cost_usd if exact else None)


class _TracedStream:
    """Wraps a provider stream (sync or async); records the call once it is exhausted or closed."""

    def __init__(self, inner: Any, acc: _Accumulator):
        object.__setattr__(self, "_inner", inner)
        object.__setattr__(self, "_acc", acc)

    def __getattr__(self, name: str) -> Any:
        return getattr(object.__getattribute__(self, "_inner"), name)

    def __iter__(self) -> Iterator[Any]:
        try:
            for event in self._inner:
                self._acc.feed(event)
                yield event
        except Exception as exc:
            self._acc.finish(error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            self._acc.finish()

    async def __aiter__(self) -> Any:
        try:
            async for event in self._inner:
                self._acc.feed(event)
                yield event
        except Exception as exc:
            self._acc.finish(error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            self._acc.finish()

    def __enter__(self) -> "_TracedStream":
        if hasattr(self._inner, "__enter__"):
            self._inner.__enter__()
        return self

    def __exit__(self, *exc: Any) -> Any:
        self._acc.finish()
        return self._inner.__exit__(*exc) if hasattr(self._inner, "__exit__") else None

    async def __aenter__(self) -> "_TracedStream":
        if hasattr(self._inner, "__aenter__"):
            await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> Any:
        self._acc.finish()
        return await self._inner.__aexit__(*exc) if hasattr(self._inner, "__aexit__") else None


def _prompt_of(kwargs: dict[str, Any]) -> dict[str, Any]:
    return {k: kwargs[k] for k in ("system", "messages") if k in kwargs}


def _traced(fn: Callable, provider: "_ProviderShape", cap: "SpendCap | None" = None) -> Callable:
    """Trace ``create``: plain responses, ``stream=True`` responses, and async clients (awaitable results)."""
    @functools.wraps(fn)
    def inner(*args: Any, **kwargs: Any) -> Any:
        _check_cancelled()
        start = time.perf_counter()
        model = kwargs.get("model", "unknown")
        prompt = _prompt_of(kwargs)
        reservation = _Reservation(cap, kwargs)  # raises BudgetExceeded before anything is sent

        def failed(exc: Exception) -> None:
            record_call(model=model, prompt=prompt, latency_ms=(time.perf_counter() - start) * 1000,
                        error=f"{type(exc).__name__}: {exc}")
            reservation.settle(None)

        def done(response: Any) -> Any:
            if kwargs.get("stream"):
                return _TracedStream(response, _Accumulator(provider, model, prompt, start, reservation))
            tokens_in, tokens_out = provider.usage(response)
            call = record_call(model=getattr(response, "model", None) or model, prompt=prompt,
                               output=provider.text(response), input_tokens=tokens_in, output_tokens=tokens_out,
                               latency_ms=(time.perf_counter() - start) * 1000, **_cache_tokens(response))
            reservation.settle(call.cost_usd if (tokens_in or tokens_out) else None)
            return response

        try:
            response = fn(*args, **kwargs)
        except Exception as exc:
            failed(exc)
            raise
        if inspect.isawaitable(response):  # async client
            async def finish_async() -> Any:
                try:
                    awaited = await response
                except Exception as exc:
                    failed(exc)
                    raise
                return done(awaited)
            return finish_async()
        return done(response)
    return inner


class _TracedStreamManager:
    """Wraps Anthropic's ``messages.stream(...)`` context manager (sync and async)."""

    def __init__(self, manager: Any, acc: _Accumulator):
        self._manager, self._acc, self._stream = manager, acc, None

    def __getattr__(self, name: str) -> Any:
        return getattr(self._manager, name)

    def _final(self) -> Any:
        return getattr(self._stream, "current_message_snapshot", None)

    def __enter__(self) -> Any:
        self._stream = self._manager.__enter__()
        return self._stream

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        self._acc.finish(error=f"{exc_type.__name__}: {exc}" if exc_type else None, final=self._final())
        return self._manager.__exit__(exc_type, exc, tb)

    async def __aenter__(self) -> Any:
        self._stream = await self._manager.__aenter__()
        return self._stream

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> Any:
        self._acc.finish(error=f"{exc_type.__name__}: {exc}" if exc_type else None, final=self._final())
        return await self._manager.__aexit__(exc_type, exc, tb)


def _traced_stream_manager(fn: Callable, provider: "_ProviderShape", cap: "SpendCap | None" = None) -> Callable:
    @functools.wraps(fn)
    def inner(*args: Any, **kwargs: Any) -> Any:
        _check_cancelled()
        reservation = _Reservation(cap, kwargs)
        acc = _Accumulator(provider, kwargs.get("model", "unknown"), _prompt_of(kwargs), time.perf_counter(),
                           reservation)
        try:
            manager = fn(*args, **kwargs)
        except Exception:
            reservation.settle(None)
            raise
        return _TracedStreamManager(manager, acc)
    return inner


def _anthropic_usage(r: Any) -> tuple[int, int]:
    u = getattr(r, "usage", None)
    return int(getattr(u, "input_tokens", 0) or 0), int(getattr(u, "output_tokens", 0) or 0)


def _cache_tokens(r: Any) -> dict[str, int]:
    """Anthropic reports cached prompt tokens apart from ``input_tokens``. (OpenAI's are inside ``prompt_tokens``
    and are priced as normal input, which overstates rather than hides their cost.)"""
    u = getattr(r, "usage", None)
    written = int(getattr(u, "cache_creation_input_tokens", 0) or 0)
    hour = int(getattr(getattr(u, "cache_creation", None), "ephemeral_1h_input_tokens", 0) or 0)
    return {"cache_write_tokens": max(0, written - hour), "cache_write_1h_tokens": hour,
            "cache_read_tokens": int(getattr(u, "cache_read_input_tokens", 0) or 0)}


def _anthropic_text(r: Any) -> str:
    return "".join(getattr(b, "text", "") for b in getattr(r, "content", []) or [])


def _openai_usage(r: Any) -> tuple[int, int]:
    u = getattr(r, "usage", None)
    return int(getattr(u, "prompt_tokens", 0) or 0), int(getattr(u, "completion_tokens", 0) or 0)


def _openai_text(r: Any) -> str:
    choices = getattr(r, "choices", None) or []
    return getattr(getattr(choices[0], "message", None), "content", "") if choices else ""


def _anthropic_feed(acc: _Accumulator, event: Any) -> None:
    kind = getattr(event, "type", None)
    if kind == "message_start":
        message = getattr(event, "message", None)
        acc.model = getattr(message, "model", None) or acc.model
        acc.input_tokens = int(getattr(getattr(message, "usage", None), "input_tokens", 0) or 0)
        acc.cache = _cache_tokens(message)
    elif kind == "content_block_delta":
        acc.text.append(getattr(getattr(event, "delta", None), "text", "") or "")
    elif kind == "message_delta":
        acc.output_tokens = int(getattr(getattr(event, "usage", None), "output_tokens", 0) or 0)


def _openai_feed(acc: _Accumulator, chunk: Any) -> None:
    acc.model = getattr(chunk, "model", None) or acc.model
    for choice in getattr(chunk, "choices", None) or []:
        acc.text.append(getattr(getattr(choice, "delta", None), "content", None) or "")
    usage = getattr(chunk, "usage", None)  # only with stream_options={"include_usage": True}
    if usage is not None:
        acc.input_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        acc.output_tokens = int(getattr(usage, "completion_tokens", 0) or 0)


class _ProviderShape:
    def __init__(self, usage: Callable, text: Callable, feed: Callable):
        self.usage, self.text, self.feed = usage, text, feed


ANTHROPIC = _ProviderShape(_anthropic_usage, _anthropic_text, _anthropic_feed)
OPENAI = _ProviderShape(_openai_usage, _openai_text, _openai_feed)


def wrap_anthropic(client: Any, cap: "SpendCap | None" = None) -> Any:
    """Return a client (``Anthropic`` or ``AsyncAnthropic``) whose ``messages.create`` (including
    ``stream=True``) and ``messages.stream`` calls are recorded with real token usage. With ``cap``, a call
    that could take the day's spend over the cap raises ``BudgetExceeded`` instead of being sent, and the parts
    of the client the cap cannot cover (batches, raw requests, ...) raise ``UntrackedCall``."""
    patched: dict[str, Any] = {"messages": _wrap_namespace(client.messages, "messages", cap)}
    beta = getattr(client, "beta", None)
    if hasattr(beta, "messages"):
        patched["beta"] = _Proxy(beta, {"messages": _wrap_namespace(beta.messages, "messages", cap)}, cap is not None)
    patched.update(_rewrapped(client, lambda c: wrap_anthropic(c, cap)))
    return _Proxy(client, patched, guarded=cap is not None)


def wrap_openai(client: Any, cap: "SpendCap | None" = None) -> Any:
    """Return a client (``OpenAI`` or ``AsyncOpenAI``) whose ``chat.completions.create`` calls, streamed or not,
    are recorded. Streams report usage only with ``stream_options={"include_usage": True}``; otherwise tokens
    are estimated from the text."""
    chat = _Proxy(client.chat, {"completions": _wrap_namespace(client.chat.completions, "completions", cap)}, cap is not None)
    return _Proxy(client, {"chat": chat, **_rewrapped(client, lambda c: wrap_openai(c, cap))}, guarded=cap is not None)
