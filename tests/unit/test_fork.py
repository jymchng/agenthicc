"""SUBAGENT-33: the recorder, the fork source, the warm-up gate and the reserved role."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from agenthicc.subagents.fork import (
    ForkBase,
    ForkRefusal,
    ForkSource,
    ForkWarmup,
    PrefixRecorder,
    ReleaseOnFirstAnswer,
    fork_directive,
)
from agenthicc.subagents.types import (
    DEFAULT_REGISTRY,
    FORK_SPEC,
    FORK_TYPE,
    SubagentTypeRegistry,
    SubagentTypeSpec,
)

pytestmark = pytest.mark.unit


class _Transport:
    """Records what it was asked and answers with a fixed object."""

    def __init__(self, answer: object = "answer") -> None:
        self.answer = answer
        self.requests: list[tuple[list[object], dict[str, object]]] = []
        self.marker = "kept"

    async def complete(self, messages: list[object], **kwargs: object) -> object:
        self.requests.append((messages, kwargs))
        return self.answer


_SCHEMAS = [{"name": "read_file"}, {"name": "spawn_subagents"}]


async def test_the_recorder_keeps_the_last_request_that_carried_tools() -> None:
    inner = _Transport()
    recorder = PrefixRecorder(inner)
    await recorder.complete(
        ["first"], model="m", system="S1", tools=_SCHEMAS, max_tokens=10, temperature=0.2
    )
    await recorder.complete(
        ["first", "second"],
        model="m",
        system="S2",
        tools=_SCHEMAS,
        max_tokens=10,
        temperature=0.2,
        top_p=None,
    )

    last = recorder.last
    assert last is not None
    assert last.system == "S2"
    assert last.messages == ("first", "second")
    assert last.tool_names == ("read_file", "spawn_subagents")
    assert last.model == "m"
    assert dict(last.options) == {"max_tokens": 10, "temperature": 0.2}
    assert len(inner.requests) == 2


async def test_a_summary_call_without_tools_is_not_an_agent_request() -> None:
    recorder = PrefixRecorder(_Transport())
    await recorder.complete(["a"], model="m", system="S", tools=_SCHEMAS)
    await recorder.complete(["summarise"], model="m", system="summariser", stream=False)

    assert recorder.last is not None
    assert recorder.last.system == "S"


async def test_the_recorder_passes_everything_else_through() -> None:
    inner = _Transport(answer="the answer")
    recorder = PrefixRecorder(inner)

    assert await recorder.complete(["a"], model="m", system="S", tools=_SCHEMAS) == "the answer"
    assert recorder.marker == "kept"


def _tool_a() -> None: ...


def _tool_b() -> None: ...


def _source(tool_names: tuple[str, ...] = ("read_file", "spawn_subagents")) -> ForkSource:
    recorder = PrefixRecorder(_Transport())
    source = ForkSource()
    source.bind(recorder, lambda: {name: _tool_a for name in tool_names})
    return source


async def test_nothing_can_be_forked_before_a_request_was_made() -> None:
    refusal = _source().capture()

    assert isinstance(refusal, ForkRefusal)
    assert refusal.code == "fork_unavailable"
    assert isinstance(ForkSource().capture(), ForkRefusal)


async def test_a_tool_that_left_the_agent_refuses_the_fork_and_names_it() -> None:
    recorder = PrefixRecorder(_Transport())
    await recorder.complete(["a"], model="m", system="S", tools=_SCHEMAS)
    source = ForkSource()
    source.bind(recorder, lambda: {"read_file": _tool_a})

    refusal = source.capture()

    assert isinstance(refusal, ForkRefusal)
    assert refusal.code == "fork_unavailable"
    assert "spawn_subagents" in refusal.message


async def test_a_captured_base_is_a_copy_the_parent_cannot_change() -> None:
    parent_messages: list[object] = [{"role": "user", "content": "hello"}]
    recorder = PrefixRecorder(_Transport())
    await recorder.complete(parent_messages, model="m", system="S", tools=_SCHEMAS)
    read_file, spawn = _tool_a, _tool_b
    source = ForkSource()
    source.bind(recorder, lambda: {"spawn_subagents": spawn, "read_file": read_file})

    base = source.capture()
    assert isinstance(base, ForkBase)
    parent_messages[0]["content"] = "changed"  # type: ignore[index]

    assert base.request.messages == ({"role": "user", "content": "hello"},)
    # The tools are the parent's own objects, in the recorded order.
    assert base.tools == (read_file, spawn)


def test_the_fork_role_is_reserved_and_never_listed() -> None:
    registry = SubagentTypeRegistry()

    assert registry.get(FORK_TYPE) is FORK_SPEC
    assert FORK_TYPE not in registry
    assert FORK_TYPE not in registry.names()
    assert FORK_TYPE not in DEFAULT_REGISTRY.names()
    with pytest.raises(ValueError, match="reserved"):
        registry.register(SubagentTypeSpec(name=FORK_TYPE, allowed_tools=None, system_prompt="x"))
    assert registry.get(FORK_TYPE) is FORK_SPEC


def test_the_fork_role_declares_no_narrowing_of_any_kind() -> None:
    assert FORK_SPEC.allowed_tools is None
    assert FORK_SPEC.capabilities is None
    assert FORK_SPEC.permissions is None
    assert FORK_SPEC.policy is None
    assert FORK_SPEC.output_schema is None
    assert FORK_SPEC.completion_evidence == "none"


def test_the_directive_holds_everything_specific_to_the_worker() -> None:
    text = fork_directive(
        "Check the 429 path.",
        nesting="## NESTING DEPTH\nYou are a subagent at depth 1.",
        contract="## FINAL RESPONSE CONTRACT\nReturn it all.",
        context="Only the retry module.",
    )

    for part in (
        "[FORK]",
        "Check the 429 path.",
        "NESTING DEPTH",
        "FINAL RESPONSE CONTRACT",
        "Only the retry module.",
    ):
        assert part in text


async def test_siblings_wait_for_the_leader_and_the_leader_never_waits() -> None:
    gate = ForkWarmup("leader")
    await asyncio.wait_for(gate.wait("leader"), 1)

    sibling = asyncio.create_task(gate.wait("sibling"))
    await asyncio.sleep(0)
    assert not sibling.done()
    gate.release()
    await asyncio.wait_for(sibling, 1)
    assert gate.released


class _Stream:
    def __init__(self, chunks: list[str], *, fail: bool = False) -> None:
        self._chunks = chunks
        self._fail = fail

    def __aiter__(self) -> AsyncIterator[str]:
        return self._iterate()

    async def _iterate(self) -> AsyncIterator[str]:
        for chunk in self._chunks:
            yield chunk
        if self._fail:
            raise RuntimeError("stream broke")


async def test_the_gate_opens_on_the_first_chunk_not_on_the_open_connection() -> None:
    gate = ForkWarmup("leader")
    transport = ReleaseOnFirstAnswer(_Transport(answer=_Stream(["a", "b"])), gate)

    stream = await transport.complete(["m"], model="m", system="S", tools=_SCHEMAS)
    assert not gate.released
    chunks = [chunk async for chunk in stream]  # type: ignore[attr-defined]

    assert chunks == ["a", "b"]
    assert gate.released


async def test_a_whole_answer_a_failed_call_and_an_empty_stream_all_open_the_gate() -> None:
    whole = ForkWarmup("leader")
    await ReleaseOnFirstAnswer(_Transport(answer="done"), whole).complete(["m"])
    assert whole.released

    class _Failing:
        async def complete(self, messages: list[object], **kwargs: object) -> object:
            raise ConnectionError("down")

    failed = ForkWarmup("leader")
    with pytest.raises(ConnectionError):
        await ReleaseOnFirstAnswer(_Failing(), failed).complete(["m"])
    assert failed.released

    empty = ForkWarmup("leader")
    stream = await ReleaseOnFirstAnswer(_Transport(answer=_Stream([])), empty).complete(["m"])
    assert [chunk async for chunk in stream] == []  # type: ignore[attr-defined]
    assert empty.released


def _spawn_tool() -> object:
    from agenthicc.subagents.tool import SubagentToolSelection, make_spawn_subagents_tool
    from agenthicc.tools.surface import ToolSurface

    return make_spawn_subagents_tool(None, "offline", SubagentToolSelection(ToolSurface(0, ())))


@pytest.mark.parametrize(
    ("task", "code"),
    [
        ({"fork": True, "type": "researcher", "task": "Look."}, "fork_has_no_type"),
        ({"fork": True, "task": "Look.", "model": "other-model"}, "fork_option_conflict"),
        ({"fork": True, "task": "Look.", "effort": "high"}, "fork_option_conflict"),
        ({"fork": True, "task": "Look.", "provider": "work"}, "fork_option_conflict"),
        ({"fork": True, "task": "Look.", "workflow": "code-plan"}, "fork_option_conflict"),
        ({"fork": True, "task": "Look.", "params": {"a": "b"}}, "fork_option_conflict"),
    ],
)
async def test_a_fork_with_a_role_or_a_routing_choice_is_refused_by_name(
    task: dict[str, object], code: str
) -> None:
    spawn = _spawn_tool()

    result = await spawn(tasks=[task])  # type: ignore[operator]

    assert result["ok"] is False
    assert result["error_code"] == code
    assert code in result["error"]


async def test_a_fork_from_an_agent_that_cannot_be_forked_is_refused() -> None:
    spawn = _spawn_tool()

    result = await spawn(tasks=[{"fork": True, "task": "Look."}])  # type: ignore[operator]

    assert result["ok"] is False
    assert result["error_code"] == "fork_unavailable"


async def test_fork_must_be_a_boolean() -> None:
    spawn = _spawn_tool()

    result = await spawn(tasks=[{"fork": "yes", "task": "Look."}])  # type: ignore[operator]

    assert result["ok"] is False
    assert "fork must be true or false" in result["error"]


async def test_a_task_without_type_and_without_fork_still_names_the_missing_field() -> None:
    spawn = _spawn_tool()

    result = await spawn(tasks=[{"task": "Look."}])  # type: ignore[operator]

    assert result["ok"] is False
    assert "missing 'type'" in result["error"]


async def test_wrappers_stay_transparent_to_optional_transport_methods() -> None:
    class _Counting(_Transport):
        def count_tokens(self) -> int:
            return 42

    class _Proxy:
        """A wrapper that, like the pool's, finds optional methods through ``__getattr__``."""

        def __init__(self, inner: object) -> None:
            self._inner = inner

        def __getattr__(self, name: str) -> object:
            return object.__getattribute__(self._inner, name)

    recorder = PrefixRecorder(ReleaseOnFirstAnswer(_Proxy(_Counting()), ForkWarmup("a")))

    assert recorder.count_tokens() == 42  # type: ignore[operator]
    with pytest.raises(AttributeError):
        _ = recorder.not_a_transport_method


async def test_the_recorder_keeps_request_options_that_cannot_be_deep_copied() -> None:
    from types import MappingProxyType

    options = MappingProxyType({"reasoning": {"effort": "high"}})
    recorder = PrefixRecorder(_Transport())

    await recorder.complete(["a"], model="m", system="S", tools=_SCHEMAS, request_options=options)

    assert recorder.last is not None
    assert recorder.last.options["request_options"] is options
