"""wrap_anthropic / wrap_openai: plain, streamed and async calls are all recorded with their usage."""
import asyncio
from types import SimpleNamespace as NS

import pytest

from gauge import wrap_anthropic, wrap_openai
from gauge.tracing import capture

USAGE = NS(input_tokens=1000, output_tokens=200)


def _message(text="hello"):
    return NS(model="claude-haiku-5-5", usage=USAGE, content=[NS(text=text)])


def _anthropic_events(fail_after=None):
    events = [
        NS(type="message_start", message=NS(model="claude-haiku-5-5", usage=NS(input_tokens=1000, output_tokens=1))),
        NS(type="content_block_delta", delta=NS(text="hel")),
        NS(type="content_block_delta", delta=NS(text="lo")),
        NS(type="message_delta", usage=NS(output_tokens=200)),
        NS(type="message_stop"),
    ]
    for i, event in enumerate(events):
        if fail_after is not None and i == fail_after:
            raise ConnectionError("stream dropped")
        yield event


class _StreamManager:
    def __init__(self):
        self.closed = False

    def __enter__(self):
        return NS(text_stream=iter(["hel", "lo"]), current_message_snapshot=_message())

    def __exit__(self, *exc):
        self.closed = True
        return False


class FakeAnthropic:
    def __init__(self, fail_after=None):
        self.messages = NS(create=self._create, stream=lambda **kw: _StreamManager())
        self.fail_after = fail_after

    def _create(self, **kwargs):
        return _anthropic_events(self.fail_after) if kwargs.get("stream") else _message()


class _AsyncEvents:
    def __init__(self, events):
        self._events = iter(events)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self._events)
        except StopIteration:
            raise StopAsyncIteration


class _AsyncStreamManager:
    async def __aenter__(self):
        return NS(current_message_snapshot=_message("async streamed"))

    async def __aexit__(self, *exc):
        return False


class FakeAsyncAnthropic:
    def __init__(self):
        async def create(**kwargs):
            return _AsyncEvents(list(_anthropic_events())) if kwargs.get("stream") else _message("async")
        self.messages = NS(create=create, stream=lambda **kw: _AsyncStreamManager())


def _openai_chunks(with_usage):
    yield NS(model="gpt-x", choices=[NS(delta=NS(content="par"))], usage=None)
    yield NS(model="gpt-x", choices=[NS(delta=NS(content="is"))], usage=None)
    if with_usage:
        yield NS(model="gpt-x", choices=[], usage=NS(prompt_tokens=50, completion_tokens=2))


class FakeOpenAI:
    def __init__(self):
        def create(**kwargs):
            if kwargs.get("stream"):
                return _openai_chunks(bool(kwargs.get("stream_options")))
            return NS(model="gpt-x", usage=NS(prompt_tokens=50, completion_tokens=2),
                      choices=[NS(message=NS(content="paris"))])
        self.chat = NS(completions=NS(create=create))


MSGS = [{"role": "user", "content": "hi"}]


def test_anthropic_plain_call():
    client = wrap_anthropic(FakeAnthropic())
    with capture() as calls:
        client.messages.create(model="claude-haiku-5-5", messages=MSGS, max_tokens=10)
    assert calls[0].output == "hello" and calls[0].input_tokens == 1000 and calls[0].cost_usd > 0


def test_anthropic_stream_true_records_once_with_usage():
    client = wrap_anthropic(FakeAnthropic())
    with capture() as calls:
        stream = client.messages.create(model="claude-haiku-5-5", messages=MSGS, max_tokens=10, stream=True)
        assert calls == []                                  # nothing recorded until the stream is consumed
        kinds = [e.type for e in stream]
    assert kinds[0] == "message_start" and len(calls) == 1
    call = calls[0]
    assert call.output == "hello" and call.input_tokens == 1000 and call.output_tokens == 200
    assert call.prompt == {"messages": MSGS} and call.error is None


def test_anthropic_stream_error_is_recorded_and_reraised():
    client = wrap_anthropic(FakeAnthropic(fail_after=2))
    with capture() as calls:
        with pytest.raises(ConnectionError):
            for _ in client.messages.create(model="claude-haiku-5-5", messages=MSGS, max_tokens=10, stream=True):
                pass
    assert len(calls) == 1 and "stream dropped" in calls[0].error and calls[0].output == "hel"


def test_anthropic_messages_stream_helper():
    client = wrap_anthropic(FakeAnthropic())
    with capture() as calls:
        with client.messages.stream(model="claude-haiku-5-5", messages=MSGS, max_tokens=10) as stream:
            assert "".join(stream.text_stream) == "hello"
    assert len(calls) == 1 and calls[0].output == "hello" and calls[0].output_tokens == 200


def test_async_anthropic_plain_stream_and_helper():
    client = wrap_anthropic(FakeAsyncAnthropic())

    async def main():
        await client.messages.create(model="claude-haiku-5-5", messages=MSGS, max_tokens=10)
        stream = await client.messages.create(model="claude-haiku-5-5", messages=MSGS, max_tokens=10, stream=True)
        async for _ in stream:
            pass
        async with client.messages.stream(model="claude-haiku-5-5", messages=MSGS, max_tokens=10):
            pass

    with capture() as calls:
        asyncio.run(main())
    assert [c.output for c in calls] == ["async", "hello", "async streamed"]
    assert all(c.input_tokens == 1000 for c in calls)


def test_openai_plain_and_streamed():
    client = wrap_openai(FakeOpenAI())
    with capture() as calls:
        client.chat.completions.create(model="gpt-x", messages=MSGS)
        list(client.chat.completions.create(model="gpt-x", messages=MSGS, stream=True,
                                            stream_options={"include_usage": True}))
        list(client.chat.completions.create(model="gpt-x", messages=MSGS, stream=True))
    assert [c.output for c in calls] == ["paris", "paris", "paris"]
    assert calls[1].input_tokens == 50 and calls[1].output_tokens == 2       # real usage from the last chunk
    assert calls[2].input_tokens > 0 and calls[2].output_tokens > 0          # estimated: no usage was sent


def test_wrapped_client_passes_other_attributes_through():
    raw = FakeAnthropic()
    raw.api_key = "k"
    assert wrap_anthropic(raw).api_key == "k"
