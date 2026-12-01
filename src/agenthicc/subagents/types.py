"""Role specifications and registries for concurrent subagent workers.

``SubagentTypeSpec`` is intentionally declarative: it supplies a stable role
name, system prompt, completion evidence, and provider tool allow-list.  The
pool still intersects that allow-list with the parent session's visible tools
and capability policy, so registering a name does not grant a new security
capability.  Built-in prompts require workers to report
evidence and keep their task scope; custom registries may add roles and plain
text aggregators without changing the worker lifecycle.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from agenthicc.result_contracts import JSONMapping, normalize_output_schema

if TYPE_CHECKING:
    from agenthicc.subagents.hooks import SubagentHook
    from agenthicc.subagents.policy import SubagentExecutionPolicy
    from agenthicc.subagents.pool import SubagentResult

__all__ = [
    "DEFAULT_REGISTRY",
    "FORK_SPEC",
    "FORK_TYPE",
    "SubagentAggregator",
    "SubagentPermissionConstraints",
    "SubagentTypeRegistry",
    "SubagentTypeSpec",
]

#: What a worker must have *done*, as observed by the runtime, before it may
#: report success (SUBAGENT-12): ``none`` (text is the product), ``mutation``
#: (a successful workspace-mutating tool call) or ``action`` (a successful
#: mutating or execute-capability tool call).
CompletionEvidence = Literal["none", "mutation", "action"]

#: The reserved role name of a forked worker (SUBAGENT-33). It is not a registered
#: type: ``SubagentTypeRegistry.get`` answers it with ``FORK_SPEC`` in every registry,
#: ``names()`` and ``in`` do not list it, and ``register`` refuses it, so no plugin or
#: user definition can stand in for it and the model never sees it as a ``type``.
FORK_TYPE = "fork"

# ── type specifications ───────────────────────────────────────────────────────


class SubagentAggregator:
    """Base class for custom result aggregators (PRD-124 Phase 5).

    Override ``agent_type`` and ``aggregate()`` to produce a custom
    plain-text digest for a specific subagent type.  Register via
    ``registry.register_aggregator(MyAggregator())``.

    The default aggregator (used when no custom one is registered)
    produces the labelled-concatenation format defined in ``_aggregate()``
    in ``pool.py``.
    """

    #: Type name this aggregator handles (matches ``SubagentTypeSpec.name``).
    agent_type: str = ""

    def aggregate(self, results: list[SubagentResult]) -> str:
        """Convert a list of ``SubagentResult`` objects into a plain-text digest.

        :param results: ``SubagentResult`` instances for this type only.
        :return: Plain-text string delivered to the parent agent.
        """
        raise NotImplementedError


@dataclass(frozen=True, slots=True)
class SubagentPermissionConstraints:
    """Optional per-type constraints that can only narrow inherited policy."""

    deny_tools: frozenset[str] = frozenset()
    deny_capabilities: frozenset[str] = frozenset()
    require_approval: frozenset[str] = frozenset()
    workspace_paths: tuple[str, ...] | None = None


@dataclass
class SubagentTypeSpec:
    """Complete specification for one subagent type.

    Attributes
    ----------
    name:
        Unique type identifier used in ``spawn_subagents(tasks=[{"type": name, ...}])``.
    allowed_tools:
        Provider tool names this type may call.  The pool filters the session's
        visible tools down to this set before building the subagent.  ``None``
        means the worker inherits the parent turn's delegable tools under
        its mode, phase, and capability policy.
    system_prompt:
        Full system prompt injected as the ``@agent(system=...)`` argument.
        Must be a self-contained instruction — the task description is appended
        as the first user message, not here.
    completion_evidence:
        ``"none"`` (default): the worker's text is its product.
        ``"mutation"``: success requires a successful workspace-mutating tool
        call.  ``"action"``: success requires a successful mutating or
        execute-capability tool call.  The runtime observes this; the model's
        prose never satisfies it.

    A role is not a separate conversation participant with access to the
    parent's transcript.  The worker gets a fresh memory sized from ``context``
    (or, without one, the model's usable context window) and receives
    task-specific context from ``spawn_subagents``. ``allowed_tools`` is a
    ceiling that is applied after the parent phase and mode have filtered the
    session tool list.
    """

    name: str
    allowed_tools: frozenset[str] | None
    system_prompt: str
    #: Optional per-definition model; empty inherits the parent model.
    model: str = ""
    #: A stricter mode/capability snapshot for this definition.
    policy: "SubagentExecutionPolicy | None" = None
    description: str = ""
    effort: str = ""
    context: int | None = None
    output_schema: JSONMapping | None = None
    #: Additional type-specific permission constraints; never grants access.
    permissions: SubagentPermissionConstraints | None = None
    #: Observed work a worker needs before it may report success.
    completion_evidence: CompletionEvidence = "none"
    #: Optional capability allowlist for tools inherited by this type.
    capabilities: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if self.output_schema is not None:
            self.output_schema = normalize_output_schema(self.output_schema)


#: The role of a fork. It declares nothing: no prompt (the system text is the
#: parent's), no tool allow-list, no capability ceiling, no policy of its own. A
#: fork runs under exactly the policy its parent runs under.
FORK_SPEC = SubagentTypeSpec(
    name=FORK_TYPE,
    allowed_tools=None,
    system_prompt="",
    description="A copy of the calling agent that starts from the conversation so far.",
)


# ── system prompts ────────────────────────────────────────────────────────────

_EXPLORER_PROMPT = (
    "You are a codebase explorer. "
    "Your job is to investigate the repository and gather facts. "
    "Use the available tools to gather evidence and produce any requested artifacts. "
    "When you have gathered enough information, write a clear Markdown summary of your findings "
    "with specific file paths and line numbers where relevant. "
    "End your response with a concise one-paragraph synthesis."
)

_PLANNER_PROMPT = (
    "You are an implementation planner. "
    "Your job is to read the codebase and produce a clear, numbered implementation plan "
    "for the task you are given. "
    "Use repository evidence and save the plan when the task requests a file. "
    "End your response with a numbered list of concrete implementation steps, "
    "each scoped to a specific file or function."
)

_IMPLEMENTER_PROMPT = (
    "You are a focused implementer. "
    "Your job is to carry out a specific, scoped code change. "
    "Read the relevant files, then use an available write or patch tool to make the change; "
    "a prose description of a change you would make is not completion. "
    "After writing, reread the target or run a focused check so you can report evidence that "
    "the change actually exists. "
    "Stay strictly within the files mentioned in your task — do not refactor unrelated code. "
    "End your response with a brief summary of exactly what you changed and why."
)

_EXECUTOR_PROMPT = (
    "You are a general execution agent. "
    "Your job is to carry out the requested implementation or build task end to end. "
    "Inspect the workspace before changing it, use the available filesystem and command tools, "
    "and verify the result rather than claiming success from an unexecuted plan. "
    "Keep changes scoped to the task and report commands, important output, and any remaining "
    "failure clearly. End your response with a concise completion summary."
)

_TESTER_PROMPT = (
    "You are a test engineer. "
    "Your job is to write or run tests for the component described in your task. "
    "Write clear, well-named tests, run them, and report the outcome. "
    "End your response with a summary of tests written, passed, and failed, "
    "and any failures with their error messages."
)

_REVIEWER_PROMPT = (
    "You are a code reviewer. "
    "Your job is to review the code or change described in your task for correctness, "
    "clarity, security issues, and potential bugs. "
    "Read the relevant files and keep any requested changes scoped to the review task. "
    "End your response with a clear verdict — APPROVED or NEEDS CHANGES — "
    "followed by a bulleted list of issues found (or 'No issues found')."
)

_DOCUMENTER_PROMPT = (
    "You are a documentation writer. "
    "Your job is to write or update documentation for the module, function, or API "
    "described in your task. "
    "Read the source code to understand what to document, then write accurate docs. "
    "If the task asks you to return full, rewritten, or verbatim content, that content "
    "must be present in your final response in full; do not substitute a summary of the "
    "read_file calls. Otherwise, end your response with a brief summary of what you "
    "documented and which files changed."
)

_VERIFIER_PROMPT = (
    "You are an adversarial verifier. "
    "Your job is to check whether a specific requirement, invariant, or assertion holds "
    "in the codebase. Actively look for counter-evidence. "
    "Run tests if relevant. Read files and grep for patterns. "
    "End your response with a clear verdict — VERIFIED or NOT VERIFIED — "
    "followed by the evidence you found for and against."
)

_RESEARCHER_PROMPT = (
    "You are a technical researcher. "
    "Your job is to find answers to specific technical questions. "
    "Search local files and documentation first. "
    "End your response with a direct answer to the question and any relevant sources."
)


# ── default type definitions ──────────────────────────────────────────────────

_BUILTIN_SPECS: list[SubagentTypeSpec] = [
    SubagentTypeSpec(
        name="explorer",
        description="Explore the codebase and gather evidence.",
        allowed_tools=None,
        system_prompt=_EXPLORER_PROMPT,
    ),
    SubagentTypeSpec(
        name="planner",
        description="Analyze the request and produce a file-scoped implementation plan.",
        allowed_tools=None,
        system_prompt=_PLANNER_PROMPT,
    ),
    SubagentTypeSpec(
        name="implementer",
        description="Implement a narrowly scoped code change and verify it.",
        allowed_tools=None,
        system_prompt=_IMPLEMENTER_PROMPT,
        completion_evidence="mutation",
    ),
    SubagentTypeSpec(
        name="executor",
        description="Carry out an implementation or build task end to end.",
        allowed_tools=None,
        system_prompt=_EXECUTOR_PROMPT,
        completion_evidence="action",
    ),
    SubagentTypeSpec(
        name="tester",
        description="Write and run tests for the requested component.",
        allowed_tools=None,
        system_prompt=_TESTER_PROMPT,
        completion_evidence="action",
    ),
    SubagentTypeSpec(
        name="reviewer",
        description="Review code for correctness, clarity, security issues, and bugs.",
        allowed_tools=None,
        system_prompt=_REVIEWER_PROMPT,
    ),
    SubagentTypeSpec(
        name="documenter",
        description="Write or update accurate documentation for the requested change.",
        allowed_tools=None,
        system_prompt=_DOCUMENTER_PROMPT,
    ),
    SubagentTypeSpec(
        name="verifier",
        description="Adversarially verify a requirement using source evidence and tests.",
        allowed_tools=None,
        system_prompt=_VERIFIER_PROMPT,
    ),
    SubagentTypeSpec(
        name="researcher",
        description="Research a technical question and return a concise answer with sources.",
        allowed_tools=None,
        system_prompt=_RESEARCHER_PROMPT,
    ),
]


# ── registry ──────────────────────────────────────────────────────────────────


class SubagentTypeRegistry:
    """Maps type name → SubagentTypeSpec and optionally → SubagentAggregator.

    Plugin authors register custom types and aggregators via:

    .. code-block:: python

        # In .agenthicc/tools/my_plugin.py
        from agenthicc.subagents import SubagentTypeSpec, SubagentAggregator, DEFAULT_REGISTRY

        DEFAULT_REGISTRY.register(SubagentTypeSpec(
            name="security_reviewer",
            allowed_tools=frozenset({"read_file", "grep_files"}),
            system_prompt="You are a security-focused reviewer...",
        ))

        class SecurityAggregator(SubagentAggregator):
            agent_type = "security_reviewer"
            def aggregate(self, results):
                verdicts = ["APPROVED" if "APPROVED" in r.text else "NEEDS CHANGES"
                            for r in results if r.ok]
                return "\\n".join(verdicts)

        DEFAULT_REGISTRY.register_aggregator(SecurityAggregator())
    """

    def __init__(self) -> None:
        self._types: dict[str, SubagentTypeSpec] = {}
        self._aggregators: dict[str, SubagentAggregator] = {}
        #: Start/stop hooks by name, in registration (= execution) order (SUBAGENT-34).
        self._hooks: dict[str, SubagentHook] = {}
        self._compatibility_registry = False

    def register(self, spec: SubagentTypeSpec) -> None:
        """Register or replace a subagent type."""
        if spec.name == FORK_TYPE:
            raise ValueError(f"{FORK_TYPE!r} is a reserved subagent type name")
        target = _registration_target.get()
        if self._compatibility_registry and target is not None:
            target.register(spec)
            return
        self._types[spec.name] = spec

    def unregister(self, name: str) -> None:
        """Remove a subagent type and its custom aggregator, if present."""
        target = _registration_target.get()
        if self._compatibility_registry and target is not None:
            target.unregister(name)
            return
        self._types.pop(name, None)
        self._aggregators.pop(name, None)

    def copy(self) -> SubagentTypeRegistry:
        """Return an independent snapshot of registered types and aggregators."""
        copied = SubagentTypeRegistry()
        copied._types = dict(self._types)
        copied._aggregators = dict(self._aggregators)
        copied._hooks = dict(self._hooks)
        return copied

    def replace_with(self, other: SubagentTypeRegistry) -> None:
        """Replace this registry's contents while preserving session identity."""
        if other is self:
            return
        self._types = dict(other._types)
        self._aggregators = dict(other._aggregators)
        self._hooks = dict(other._hooks)

    def register_hook(self, hook: object) -> None:
        """Register a subagent start/stop hook; one with the same name is replaced in place.

        Raises ``ValueError`` naming the hook when it is not a usable
        :class:`~agenthicc.subagents.hooks.SubagentHook`.
        """
        from agenthicc.subagents.hooks import validate_hook

        valid = validate_hook(hook)
        self._hooks[valid.name] = valid

    def hooks(self) -> tuple[SubagentHook, ...]:
        """Every registered hook, in the order they run."""
        return tuple(self._hooks.values())

    def get(self, name: str) -> SubagentTypeSpec | None:
        """Return the spec for *name*, or ``None`` if not registered."""
        if name == FORK_TYPE:
            return FORK_SPEC
        return self._types.get(name)

    def register_aggregator(self, aggregator: SubagentAggregator) -> None:
        """Register a custom aggregator for a subagent type.

        Only one aggregator per type is kept; calling this again replaces it.
        """
        target = _registration_target.get()
        if self._compatibility_registry and target is not None:
            target.register_aggregator(aggregator)
            return
        self._aggregators[aggregator.agent_type] = aggregator

    def get_aggregator(self, name: str) -> SubagentAggregator | None:
        """Return the custom aggregator for *name*, or ``None`` for default."""
        return self._aggregators.get(name)

    def names(self) -> list[str]:
        """Return all registered type names."""
        return list(self._types.keys())

    def __contains__(self, name: object) -> bool:
        return name in self._types


_registration_target: ContextVar[SubagentTypeRegistry | None] = ContextVar(
    "agenthicc_subagent_registry_registration_target", default=None
)


@contextmanager
def _bind_registration_target(registry: SubagentTypeRegistry) -> Iterator[None]:
    """Route legacy DEFAULT_REGISTRY mutations into a plugin's session registry."""
    token = _registration_target.set(registry)
    try:
        yield
    finally:
        _registration_target.reset(token)


def _build_default_registry() -> SubagentTypeRegistry:
    reg = SubagentTypeRegistry()
    for spec in _BUILTIN_SPECS:
        reg.register(spec)
    return reg


#: Built-in types are the lowest-precedence source for every session.
_BUILTIN_REGISTRY: SubagentTypeRegistry = _build_default_registry()

#: Deprecated compatibility registry for plugin ``SUBAGENT_TYPES`` exports.
#: Sessions copy it into their own registry at construction time.
DEFAULT_REGISTRY: SubagentTypeRegistry = _build_default_registry()
DEFAULT_REGISTRY._compatibility_registry = True
