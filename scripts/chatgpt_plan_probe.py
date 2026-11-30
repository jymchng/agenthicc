#!/usr/bin/env python3
"""PRD-268 Phase 0: probe OpenAI's Sign in with ChatGPT plan usage with a real account.

This is the go/no-go gate of PRD-268 (section 7, FR-1). Nothing in agenthicc has been run
against OpenAI's plan-usage endpoints; the PRD says so (section 15). This script is how a
maintainer with an eligible ChatGPT plan (Go, Plus, Pro or Business) finds out, and records
the answers in PRD-268 section 17.

It talks to OpenAI through the ``openai`` SDK directly (``AsyncOpenAI``), so it needs nothing
from lauren-ai. For the sign-in itself it reuses agenthicc's own credential code
(``agenthicc.providers.chatgpt``), which is the code under test, but it bypasses the
``provider login`` gate on purpose and keeps its own credential store, so a probe never
touches a real agenthicc sign-in.

HOW TO RUN IT (one eligible ChatGPT account, your own machine, a browser)
=================================================================================

    uv sync --extra dev --extra chatgpt --inexact

1. Sign in. A browser opens (or print the URL with ``--no-browser`` and paste the callback)::

       uv run python scripts/chatgpt_plan_probe.py login --plan "Plus"

   This performs the loopback PKCE sign-in with dynamic client registration and stores the
   record under ``~/.agenthicc/providers/chatgpt-probe`` (``--store DIR`` changes it). It
   prints the *shape* of the token response (field names, the type and format of
   ``earliest_refresh_at``, the granted scopes) and never a token.

2. List the account's models (section 6.5, ``GET /v1/models``, ``models`` array)::

       uv run python scripts/chatgpt_plan_probe.py models

3. Run the probes. Each one is a real request that uses a little of your plan allowance
   (about twenty small requests; no request asks for more than a few lines of output)::

       uv run python scripts/chatgpt_plan_probe.py run --model <slug> --out probe-report.json

   ``--model`` defaults to the first model whose ``visibility`` is ``list``.

4. Paste the markdown the command prints (and attach ``probe-report.json``) into PRD-268
   section 17, in the "Phase 0 results" template, and mark each section 15 question
   verified or still open. The report contains request and response *bodies* so that
   OpenAI's own error wording is on record; it is redacted of bearer tokens, API keys and
   JWTs, but read it before you share it.

5. Delete the probe credentials when done: ``rm -r ~/.agenthicc/providers/chatgpt-probe``
   (or ``uv run python scripts/chatgpt_plan_probe.py logout``), and disconnect the app in
   ChatGPT under Settings > Security and login if you want to remove the registration.

What the probes decide (PRD-268 FR-1 and section 15)
----------------------------------------------------
* Q1 the tool-declaration shape: top-level function tools, ``namespace`` tools, and
  ``additional_tools`` input items. The namespace and additional-tools shapes below are
  *hypotheses*: OpenAI's page only says tools "must be grouped in namespaces or passed as
  additional_tools input items" without showing the JSON. Read OpenAI's page, and if a
  shape is wrong give the right one with ``--shape-file shape.json``
  (``{"name": "...", "tools": [...], "input_prefix": [...]}``); the probe then tries it too.
  The verbatim error body of every rejected shape is recorded.
* Q2 reasoning-item replay with ``store: false`` (with and without
  ``include: ["reasoning.encrypted_content"]``).
* Q3 ``reasoning.effort`` for each ladder value.
* Parallel tool calls: how many ``function_call`` items one response carries.
* Streaming event names, including the function-call argument events.
* ``instructions`` length limits.
* The body of an ``unsupported_capability`` error (a request with ``temperature`` and one
  with ``max_output_tokens``, both on OpenAI's reject list).
* A usage-limit error body can not be provoked on purpose; it is recorded only if one of
  these requests happens to receive a 429, otherwise the report says "not observed".

A probe that is *rejected* is a result, not a failure of the script. The exit status is 0
whenever the probes ran; read the results and record them. If no tool shape works, PRD-268 is closed as
infeasible (FR-1).

Compliance: the requests come from your own machine and your own account, only for the
purpose of this test. Do not run it for anyone else's account, and do not run it in CI.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from openai import AsyncOpenAI

RESOURCE = "https://api.openai.com/v1"
DEFAULT_STORE = Path.home() / ".agenthicc" / "providers" / "chatgpt-probe"
EFFORT_LADDER = ("none", "minimal", "low", "medium", "high", "xhigh")
INSTRUCTION_LENGTHS = (100, 10_000, 100_000)
#: Bodies kept in the report are cut to this many characters.
MAX_BODY_CHARS = 2000

JsonObject = dict[str, object]

_USER_PROMPT = (
    "Use your tools: get the weather in Paris and get the time in UTC. "
    "Call both tools in one step, then answer in one short sentence."
)
_INSTRUCTIONS = "You are a terse assistant. Use the provided tools when they apply."
_TOOLS: tuple[JsonObject, ...] = (
    {
        "type": "function",
        "name": "get_weather",
        "description": "Get the current weather for a city.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
            "additionalProperties": False,
        },
    },
    {
        "type": "function",
        "name": "get_time",
        "description": "Get the current time in a time zone.",
        "parameters": {
            "type": "object",
            "properties": {"zone": {"type": "string"}},
            "required": ["zone"],
            "additionalProperties": False,
        },
    },
)

# -- redaction ------------------------------------------------------------------

_SECRET_PATTERNS = (
    re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*"),  # a JWT
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
)


def redact(text: str, secrets: Sequence[str] = ()) -> str:
    """*text* without JWTs, bearer tokens, API keys or any of the exact *secrets*."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "<redacted>")
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("<redacted>", text)
    return text


def clip(text: str, limit: int = MAX_BODY_CHARS) -> str:
    return text if len(text) <= limit else text[:limit] + f"... [{len(text) - limit} more chars]"


# -- one exchange ---------------------------------------------------------------


@dataclass
class Exchange:
    """One ``POST /v1/responses``: its status, parsed stream events and any error."""

    status: int
    events: list[tuple[str, JsonObject]] = field(default_factory=list)
    body_text: str = ""
    error_code: str = ""
    error_param: str = ""
    error_message: str = ""
    #: A transport failure before any answer.
    exception: str = ""

    @property
    def completed(self) -> bool:
        return self.status == 200 and any(name == "response.completed" for name, _ in self.events)

    @property
    def event_names(self) -> list[str]:
        return [name for name, _ in self.events]

    def output_items(self) -> list[JsonObject]:
        """The finished output items, from ``response.output_item.done`` events."""
        items: list[JsonObject] = []
        for name, data in self.events:
            item = data.get("item")
            if name == "response.output_item.done" and isinstance(item, dict):
                items.append({str(key): value for key, value in item.items()})
        if items:
            return items
        for name, data in self.events:
            response = data.get("response")
            if name == "response.completed" and isinstance(response, dict):
                output = response.get("output")
                if isinstance(output, list):
                    return [
                        {str(k): v for k, v in item.items()}
                        for item in output
                        if isinstance(item, dict)
                    ]
        return []

    def function_calls(self) -> list[JsonObject]:
        return [item for item in self.output_items() if item.get("type") == "function_call"]

    def reasoning_items(self) -> list[JsonObject]:
        return [item for item in self.output_items() if item.get("type") == "reasoning"]


Send = Callable[[JsonObject], Awaitable[Exchange]]


def parse_sse(text: str) -> list[tuple[str, JsonObject]]:
    """The ``(event, data)`` pairs of a server-sent-events body."""
    events: list[tuple[str, JsonObject]] = []
    for block in re.split(r"\r?\n\r?\n", text):
        name = ""
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                data_lines.append(line[len("data:") :].strip())
        if not data_lines or data_lines == ["[DONE]"]:
            continue
        try:
            data = json.loads("\n".join(data_lines))
        except ValueError:
            continue
        if isinstance(data, dict):
            payload = {str(key): value for key, value in data.items()}
            kind = name or str(payload.get("type", ""))
            events.append((kind, payload))
    return events


def error_fields(body: object) -> tuple[str, str, str]:
    """``(code, param, message)`` of an OpenAI-style error body."""
    if isinstance(body, dict):
        inner = body.get("error", body)
        if isinstance(inner, dict):
            code = inner.get("code") or inner.get("type") or ""
            param = inner.get("param") or ""
            message = inner.get("message") or ""
            return str(code), str(param), str(message)
        if isinstance(inner, str):
            return inner, "", str(body.get("error_description", ""))
    return "", "", ""


def make_send(client: AsyncOpenAI, secrets: Sequence[str]) -> Send:
    """A :data:`Send` over the OpenAI SDK's raw ``post`` (no retries, no typed parsing)."""
    import httpx
    import openai

    async def send(body: JsonObject) -> Exchange:
        try:
            response = await client.post(
                "/responses", cast_to=httpx.Response, body=body, options={"max_retries": 0}
            )
        except openai.APIStatusError as exc:
            parsed: object = exc.body
            code, param, message = error_fields(parsed)
            return Exchange(
                status=exc.status_code,
                body_text=redact(clip(exc.response.text), secrets),
                error_code=code,
                error_param=param,
                error_message=redact(clip(message, 400), secrets),
            )
        except (openai.APIConnectionError, openai.APITimeoutError) as exc:
            return Exchange(status=0, exception=type(exc).__name__)
        return Exchange(status=response.status_code, events=parse_sse(response.text))

    return send


# -- the probes -----------------------------------------------------------------


@dataclass
class Result:
    """One probe's outcome, as it appears in PRD-268 section 17."""

    name: str
    question: str
    accepted: bool
    status: int
    detail: str = ""
    error_code: str = ""
    error_param: str = ""
    error_body: str = ""
    event_names: list[str] = field(default_factory=list)


def _result(name: str, question: str, exchange: Exchange, detail: str = "") -> Result:
    return Result(
        name=name,
        question=question,
        accepted=exchange.completed,
        status=exchange.status,
        detail=detail or exchange.exception,
        error_code=exchange.error_code,
        error_param=exchange.error_param,
        error_body=exchange.body_text if not exchange.completed else "",
        event_names=sorted(set(exchange.event_names)),
    )


def base_body(model: str, **extra: object) -> JsonObject:
    """The request every probe starts from: ``store: false``, ``stream: true``, ``instructions``."""
    body: JsonObject = {
        "model": model,
        "instructions": _INSTRUCTIONS,
        "input": [{"type": "message", "role": "user", "content": _USER_PROMPT}],
        "store": False,
        "stream": True,
    }
    body.update(extra)
    return body


@dataclass(frozen=True)
class ToolShape:
    """One way of declaring tools. ``hypothesis`` shapes are guesses, not OpenAI's JSON."""

    name: str
    tools: list[object]
    input_prefix: list[object]
    hypothesis: bool


def tool_shapes(extra: Sequence[ToolShape] = ()) -> list[ToolShape]:
    tools: list[object] = [dict(tool) for tool in _TOOLS]
    return [
        ToolShape("top_level_function_tools", tools, [], hypothesis=False),
        ToolShape(
            "namespace_tools",
            [
                {
                    "type": "namespace",
                    "name": "agenthicc",
                    "description": "agenthicc tools",
                    "tools": tools,
                }
            ],
            [],
            hypothesis=True,
        ),
        ToolShape(
            "additional_tools_input_item",
            [],
            [{"type": "additional_tools", "tools": tools}],
            hypothesis=True,
        ),
        *extra,
    ]


def shape_body(model: str, shape: ToolShape, **extra: object) -> JsonObject:
    body = base_body(model, **extra)
    user_message = body["input"]
    assert isinstance(user_message, list)
    body["input"] = [*shape.input_prefix, *user_message]
    if shape.tools:
        body["tools"] = shape.tools
    return body


async def probe_tool_shapes(
    send: Send, model: str, shapes: Sequence[ToolShape]
) -> tuple[list[Result], list[tuple[ToolShape, Exchange]]]:
    """Q1, parallel calls and the streaming event names: every shape, one request each."""
    results: list[Result] = []
    working: list[tuple[ToolShape, Exchange]] = []
    for shape in shapes:
        exchange = await send(shape_body(model, shape))
        calls = exchange.function_calls()
        names = [str(call.get("name", "")) for call in calls]
        detail = f"{len(calls)} function_call item(s): {names}" if exchange.completed else ""
        label = f"{shape.name}{' (hypothesis shape)' if shape.hypothesis else ''}"
        results.append(_result(f"tool shape: {label}", "Q1", exchange, detail))
        if exchange.completed and calls:
            working.append((shape, exchange))
    return results, working


def _output_call(call: Mapping[str, object]) -> JsonObject:
    return {
        "type": "function_call",
        "call_id": call.get("call_id", ""),
        "name": call.get("name", ""),
        "arguments": call.get("arguments", "{}"),
    }


async def probe_round_trip(
    send: Send, model: str, shape: ToolShape, first: Exchange
) -> list[Result]:
    """Q2: the tool-result turn, with and without reasoning-item replay, under ``store: false``."""
    results: list[Result] = []
    calls = first.function_calls()
    outputs = [
        {"type": "function_call_output", "call_id": call.get("call_id", ""), "output": "ok"}
        for call in calls
    ]
    plain_input = [*_prefix_and_user(model, shape), *[_output_call(c) for c in calls], *outputs]
    replay_input = [
        *_prefix_and_user(model, shape),
        *first.reasoning_items(),
        *[_output_call(c) for c in calls],
        *outputs,
    ]
    variants: list[tuple[str, JsonObject]] = [
        ("tool result turn, no reasoning replay", _turn(model, shape, plain_input)),
        (
            "tool result turn, include reasoning.encrypted_content, no replay",
            _turn(model, shape, plain_input, include=["reasoning.encrypted_content"]),
        ),
    ]
    if first.reasoning_items():
        variants.append(
            (
                "tool result turn, reasoning items replayed",
                _turn(model, shape, replay_input, include=["reasoning.encrypted_content"]),
            )
        )
    for name, body in variants:
        results.append(_result(f"round trip: {name}", "Q2", await send(body)))
    return results


def _prefix_and_user(model: str, shape: ToolShape) -> list[object]:
    body = shape_body(model, shape)
    items = body["input"]
    assert isinstance(items, list)
    return list(items)


def _turn(model: str, shape: ToolShape, items: list[object], **extra: object) -> JsonObject:
    body = base_body(model, **extra)
    body["input"] = items
    if shape.tools:
        body["tools"] = shape.tools
    return body


async def probe_effort(send: Send, model: str) -> list[Result]:
    """Q3: ``reasoning.effort`` for each ladder value."""
    results: list[Result] = []
    for effort in EFFORT_LADDER:
        body = base_body(model, reasoning={"effort": effort})
        body["input"] = [{"type": "message", "role": "user", "content": "Reply with the word ok."}]
        results.append(_result(f"reasoning.effort = {effort}", "Q3", await send(body)))
    return results


async def probe_instruction_limits(send: Send, model: str) -> list[Result]:
    results: list[Result] = []
    for length in INSTRUCTION_LENGTHS:
        body = base_body(model)
        body["instructions"] = ("Be terse. " * (length // 10 + 1))[:length]
        body["input"] = [{"type": "message", "role": "user", "content": "Reply with the word ok."}]
        results.append(
            _result(f"instructions of {length} characters", "instructions", await send(body))
        )
    return results


async def probe_rejected_fields(send: Send, model: str) -> list[Result]:
    """The ``unsupported_capability`` error body: fields OpenAI lists as rejected."""
    results: list[Result] = []
    for name, extra in (
        ("temperature", {"temperature": 0.2}),
        ("max_output_tokens", {"max_output_tokens": 64}),
    ):
        body = base_body(model, **extra)
        body["input"] = [{"type": "message", "role": "user", "content": "Reply with the word ok."}]
        results.append(
            _result(f"rejected field: {name}", "unsupported_capability", await send(body))
        )
    return results


async def run_probes(
    send: Send, model: str, *, extra_shapes: Sequence[ToolShape] = ()
) -> list[Result]:
    """Every probe, in order. Probes that depend on a working tool shape are skipped without one."""
    results: list[Result] = []
    shape_results, working = await probe_tool_shapes(send, model, tool_shapes(extra_shapes))
    results.extend(shape_results)
    if working:
        shape, exchange = working[0]
        results.extend(await probe_round_trip(send, model, shape, exchange))
    else:
        results.append(
            Result(
                "round trip",
                "Q2",
                accepted=False,
                status=0,
                detail="skipped: no tool shape returned a function_call",
            )
        )
    results.extend(await probe_effort(send, model))
    results.extend(await probe_instruction_limits(send, model))
    results.extend(await probe_rejected_fields(send, model))
    return results


# -- the report -----------------------------------------------------------------


def render_markdown(
    results: Sequence[Result],
    *,
    model: str,
    plan: str,
    today: str,
    login_shape: Mapping[str, str],
    models_shape: Mapping[str, str],
) -> str:
    """The PRD-268 section 17 "Phase 0 results" block, filled in."""
    lines = [
        "### Phase 0 results",
        "",
        f"- Date: {today}",
        f"- Plan: {plan or '(not stated)'}",
        f"- Model probed: {model}",
        f"- Token response shape: {json.dumps(dict(login_shape), sort_keys=True)}",
        f"- `GET /v1/models` shape: {json.dumps(dict(models_shape), sort_keys=True)}",
        "",
        "| Probe | Question | Accepted | HTTP | Error code | Error param | Detail |",
        "|---|---|---|---|---|---|---|",
    ]
    for result in results:
        lines.append(
            f"| {result.name} | {result.question} | {'yes' if result.accepted else 'no'} | "
            f"{result.status} | {result.error_code} | {result.error_param} | "
            f"{result.detail.replace('|', '/')} |"
        )
    events = sorted({name for result in results for name in result.event_names})
    lines += ["", f"Streaming event names seen: {', '.join(events) or '(none)'}", ""]
    shapes = [r for r in results if r.name.startswith("tool shape") and r.accepted]
    lines.append(
        "Q1 result: "
        + (
            "workable tool shape(s): "
            + "; ".join(r.name.removeprefix("tool shape: ") for r in shapes)
            if shapes
            else "NO workable tool shape - PRD-268 closes as infeasible (FR-1)"
        )
    )
    usage_limit = [r for r in results if r.status == 429]
    lines.append(
        "Usage-limit error body: "
        + (
            usage_limit[0].error_body
            if usage_limit
            else "not observed (cannot be provoked on purpose)"
        )
    )
    lines += ["", "Rejected-request error bodies (verbatim, redacted):", ""]
    for result in results:
        if result.error_body:
            lines += [
                f"**{result.name}** (HTTP {result.status})",
                "",
                "```json",
                result.error_body,
                "```",
                "",
            ]
    return "\n".join(lines)


def results_to_json(results: Sequence[Result]) -> list[JsonObject]:
    return [
        {
            "name": r.name,
            "question": r.question,
            "accepted": r.accepted,
            "status": r.status,
            "detail": r.detail,
            "error_code": r.error_code,
            "error_param": r.error_param,
            "error_body": r.error_body,
            "event_names": r.event_names,
        }
        for r in results
    ]


# -- sign-in and the command line -------------------------------------------------

_PUBLIC_TOKEN_FIELDS = frozenset({"expires_in", "scope", "token_type", "earliest_refresh_at"})


def describe_token_body(body: Mapping[str, object]) -> dict[str, str]:
    """The *shape* of a token response: public fields verbatim, every other one as a type."""
    shape: dict[str, str] = {}
    for key, value in body.items():
        if key in _PUBLIC_TOKEN_FIELDS:
            shape[key] = f"{type(value).__name__}: {value!r}"
        else:
            length = len(value) if isinstance(value, str) else 0
            shape[key] = f"{type(value).__name__} ({length} chars, not shown)"
    return shape


def describe_models_body(body: Mapping[str, object]) -> dict[str, str]:
    """Top-level keys and the first model's keys of ``GET /v1/models``."""
    shape = {"top_level_keys": ",".join(sorted(body))}
    models = body.get("models")
    if isinstance(models, list) and models and isinstance(models[0], dict):
        shape["model_keys"] = ",".join(sorted(str(key) for key in models[0]))
        shape["visibilities"] = ",".join(
            sorted({str(m.get("visibility")) for m in models if isinstance(m, dict)})
        )
        shape["count"] = str(len(models))
    return shape


def load_shape_file(path: Path) -> ToolShape:
    data = json.loads(path.read_text(encoding="utf-8"))
    tools = data.get("tools", [])
    prefix = data.get("input_prefix", [])
    if not isinstance(tools, list) or not isinstance(prefix, list):
        raise SystemExit(
            "--shape-file needs a JSON object with list values for tools and input_prefix"
        )
    return ToolShape(str(data.get("name", "custom_shape")), tools, prefix, hypothesis=False)


def _client(store_root: Path) -> tuple[AsyncOpenAI, list[str]]:
    from openai import AsyncOpenAI

    from agenthicc.providers.chatgpt.credentials import ChatGPTCredentials
    from agenthicc.providers.chatgpt.store import ChatGPTStore

    store = ChatGPTStore(store_root)
    client_id = store.active_client_id()
    if client_id is None:
        raise SystemExit("Not signed in. Run: chatgpt_plan_probe.py login")
    credentials = ChatGPTCredentials(store, client_id)
    record = store.load(client_id)
    secrets = [record.access_token, record.refresh_token, record.id_token] if record else []
    client = AsyncOpenAI(api_key=credentials.access_token, base_url=RESOURCE, max_retries=0)
    return client, secrets


async def _login(arguments: argparse.Namespace) -> int:
    import webbrowser

    from agenthicc.providers.chatgpt import oauth
    from agenthicc.providers.chatgpt.errors import ChatGPTAuthError
    from agenthicc.providers.chatgpt.login import ChatGPTLogin
    from agenthicc.providers.chatgpt.store import ChatGPTStore

    captured: dict[str, str] = {}
    original = oauth.exchange_code

    async def spy(
        endpoints: oauth.ChatGPTEndpoints,
        *,
        client_id: str,
        code: str,
        code_verifier: str,
        redirect_uri: str,
    ) -> oauth.FormResponse:
        response = await original(
            endpoints,
            client_id=client_id,
            code=code,
            code_verifier=code_verifier,
            redirect_uri=redirect_uri,
        )
        captured.update(describe_token_body(response.body))
        return response

    vars(oauth)["exchange_code"] = spy
    store = ChatGPTStore(arguments.store)

    async def paste() -> str:
        return await asyncio.to_thread(input, "Paste the full callback address: ")

    flow = ChatGPTLogin(
        store,
        open_browser=None if arguments.no_browser else webbrowser.open,
        read_pasted_url=paste if arguments.no_browser else None,
    )
    try:
        result = await flow.run(new_account=arguments.new_account, background_consent=False)
    except ChatGPTAuthError as exc:
        print(f"login failed: {exc}", file=sys.stderr)
        return 1
    print(f"Signed in (plan usage granted: {result.plan_usage_enabled}). Token response shape:")
    print(json.dumps(captured, indent=2, sort_keys=True))
    shape_path = Path(arguments.store) / "login-shape.json"
    await asyncio.to_thread(shape_path.write_text, json.dumps(captured, sort_keys=True), "utf-8")
    return 0


async def _list_models(arguments: argparse.Namespace) -> tuple[int, dict[str, object]]:
    import httpx

    client, secrets = _client(arguments.store)
    response = await client.get("/models", cast_to=httpx.Response, options={"max_retries": 0})
    try:
        body: object = response.json()
    except ValueError:
        body = {}
    parsed = {str(k): v for k, v in body.items()} if isinstance(body, dict) else {}
    print(redact(json.dumps(describe_models_body(parsed), indent=2, sort_keys=True), secrets))
    return response.status_code, parsed


def _pick_model(parsed: Mapping[str, object]) -> str:
    models = parsed.get("models")
    if isinstance(models, list):
        for model in models:
            if isinstance(model, dict) and model.get("visibility") == "list" and model.get("slug"):
                return str(model["slug"])
    return ""


def _read_login_shape(store: Path) -> dict[str, str]:
    path = store / "login-shape.json"
    if not path.is_file():
        return {}
    loaded: object = json.loads(path.read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in loaded.items()} if isinstance(loaded, dict) else {}


async def _run(arguments: argparse.Namespace) -> int:
    client, secrets = _client(arguments.store)
    import httpx

    response = await client.get("/models", cast_to=httpx.Response, options={"max_retries": 0})
    models_body: object = response.json() if response.status_code == 200 else {}
    parsed = {str(k): v for k, v in models_body.items()} if isinstance(models_body, dict) else {}
    model = arguments.model or _pick_model(parsed)
    if not model:
        print("No model: pass --model <slug> (GET /v1/models returned none with visibility list).")
        return 2
    extra = [load_shape_file(Path(p)) for p in arguments.shape_file]
    results = await run_probes(make_send(client, secrets), model, extra_shapes=extra)
    login_shape = await asyncio.to_thread(_read_login_shape, Path(arguments.store))
    report = render_markdown(
        results,
        model=model,
        plan=arguments.plan,
        today=time.strftime("%Y-%m-%d"),
        login_shape=login_shape,
        models_shape=describe_models_body(parsed),
    )
    report = redact(report, secrets)
    print(report)
    if arguments.out:
        await asyncio.to_thread(
            Path(arguments.out).write_text,
            redact(json.dumps(results_to_json(results), indent=2), secrets),
            "utf-8",
        )
    return 0


async def _logout(arguments: argparse.Namespace) -> int:
    from agenthicc.providers.chatgpt.credentials import logout
    from agenthicc.providers.chatgpt.store import ChatGPTStore

    store = ChatGPTStore(arguments.store)
    for client_id in store.client_ids():
        result = await logout(store, client_id)
        print(f"{client_id[-6:]}: cleared={result.cleared} revoked={result.revocation_confirmed}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0] if __doc__ else "")
    parser.add_argument(
        "--store", type=Path, default=DEFAULT_STORE, help="probe credential directory"
    )
    sub = parser.add_subparsers(dest="command", required=True)
    login = sub.add_parser("login", help="sign in with ChatGPT (loopback PKCE)")
    login.add_argument("--no-browser", action="store_true")
    login.add_argument("--new-account", action="store_true")
    login.add_argument("--plan", default="", help="your plan, for the report (not sent anywhere)")
    sub.add_parser("models", help="GET /v1/models and print its shape")
    run = sub.add_parser("run", help="run every probe and print the PRD section 17 block")
    run.add_argument("--model", default="")
    run.add_argument("--plan", default="", help="your plan, for the report (not sent anywhere)")
    run.add_argument("--out", default="", help="write the results as JSON here")
    run.add_argument("--shape-file", action="append", default=[], help="an extra tool shape (JSON)")
    sub.add_parser("logout", help="revoke and clear the probe credentials")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    handlers: dict[str, Callable[[argparse.Namespace], Awaitable[int]]] = {
        "login": _login,
        "run": _run,
        "logout": _logout,
    }
    if arguments.command == "models":
        return asyncio.run(_list_models(arguments))[0] != 200
    return asyncio.run(handlers[arguments.command](arguments))


if __name__ == "__main__":
    sys.exit(main())
