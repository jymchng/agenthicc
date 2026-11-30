"""A provider that omits or nulls fields must not end every turn (the installed lauren-ai).

A user's session died on every turn, even "hi", with ``The turn failed unexpectedly
(TypeError)``. The cause was inside lauren-ai's Anthropic transport: it streamed through the
SDK's ``messages.stream()`` helper, whose snapshot accumulator raises ``AttributeError`` or
``TypeError`` on an Anthropic-compatible provider (a proxy serving another vendor's model)
that leaves out ``usage`` or starts a text or thinking block as ``null``. lauren-ai 1.8.1
reads the raw event stream instead.

This drives the transport agenthicc actually builds (``config.build_llm_config`` then
lauren-ai's ``_build_transport``) against a real local HTTP server, so a lauren-ai release
that regresses, or a floor that admits the broken version, fails here with the same
exception the user saw.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agenthicc.config import ExecutionSettings, build_llm_config

pytestmark = pytest.mark.integration

_Event = tuple[str, dict[str, object]]


def _sse(events: list[_Event]) -> bytes:
    return b"".join(
        f"event: {name}\ndata: {json.dumps(data)}\n\n".encode() for name, data in events
    )


@contextmanager
def _provider(body: bytes) -> Iterator[str]:
    """A local server answering every POST with *body* as a server-sent-event stream."""

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("content-length", "0")))
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _message_start() -> _Event:
    message: dict[str, object] = {
        "id": "msg_1",
        "type": "message",
        "role": "assistant",
        "model": "gpt-6-luna",
        "content": [],
        "stop_reason": None,
        "stop_sequence": None,
    }
    return ("message_start", {"type": "message_start", "message": message})


def _block_start(block: dict[str, object], index: int = 0) -> _Event:
    return (
        "content_block_start",
        {"type": "content_block_start", "index": index, "content_block": block},
    )


def _delta(delta: dict[str, object], index: int = 0) -> _Event:
    return ("content_block_delta", {"type": "content_block_delta", "index": index, "delta": delta})


def _finish(**usage: object) -> list[_Event]:
    final: dict[str, object] = {
        "type": "message_delta",
        "delta": {"stop_reason": "end_turn", "stop_sequence": None},
    }
    if usage:
        final["usage"] = usage
    return [("message_delta", final), ("message_stop", {"type": "message_stop"})]


async def _stream_text(body: bytes) -> tuple[str, object]:
    """Run one streaming turn through the transport agenthicc builds; return text and usage."""
    from lauren_ai._module import _build_transport
    from lauren_ai._transport import Message

    with _provider(body) as base_url:
        settings = ExecutionSettings(
            provider="anthropic", model="gpt-6-luna", api_key="sk-ant-gate", base_url=base_url
        )
        transport = _build_transport(build_llm_config(settings))
        stream = await transport.complete(
            [Message(role="user", content="hi")], model="gpt-6-luna", stream=True
        )
        text: list[str] = []
        usage: object = None
        async for chunk in stream:
            text.append(chunk.delta or "")
            if chunk.usage is not None:
                usage = chunk.usage
        return "".join(text), usage


async def test_a_stream_with_no_usage_anywhere_completes() -> None:
    body = _sse(
        [
            _message_start(),
            _block_start({"type": "text", "text": ""}),
            _delta({"type": "text_delta", "text": "hello"}),
            ("content_block_stop", {"type": "content_block_stop", "index": 0}),
            *_finish(),
        ]
    )
    text, _ = await _stream_text(body)
    assert text == "hello"


async def test_a_block_that_starts_null_is_survived() -> None:
    """``None += str`` inside the SDK was the user's ``TypeError``."""
    body = _sse(
        [
            _message_start(),
            _block_start({"type": "text", "text": None}, 0),
            _block_start({"type": "thinking", "thinking": None, "signature": None}, 1),
            _delta({"type": "thinking_delta", "thinking": "hm"}, 1),
            _delta({"type": "text_delta", "text": "ok"}, 0),
            *_finish(output_tokens=2),
        ]
    )
    text, _ = await _stream_text(body)
    assert text == "ok"


async def test_a_null_token_count_is_reported_as_zero() -> None:
    body = _sse(
        [
            _message_start(),
            _block_start({"type": "text", "text": ""}),
            _delta({"type": "text_delta", "text": "x"}),
            *_finish(output_tokens=None),
        ]
    )
    _, usage = await _stream_text(body)
    assert getattr(usage, "output_tokens", None) == 0
