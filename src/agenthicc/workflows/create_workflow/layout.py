"""Layout checks for a generated workflow package (PRD-271).

A generated workflow keeps ``runner.py`` as its entry point and puts each phase
in a module of its own::

    runner.py            plugin class, PhaseSpecs, runner class with run(),
                         resume() and the dispatch loop
    state.py             state enum, context dataclass, checkpoint codec
    contract.py          CACHE_CONTRACT and other stable text
    phases/<phase>.py    PROMPT, make_tools(event, data), run(runner, ctx, memory)
                         and, when the phase has one, gate(runner, ctx)

:func:`check_layout` compares a package with that contract. There is one mode
and nothing turns it on or off. Every finding is advice: the only statuses are
``pass`` and ``warning`` (:data:`LayoutStatus`), so a layout finding cannot
reject a package, block its publication or send the author back to regenerate.
The entry-point rule (``runner.py`` must exist) is not a layout finding and
stays where it was, in ``validation._read_workflow_sources``.

The checks read source text only. They never import or execute the package, so
the same function serves the sandboxed validation and the static-only fallback.
"""

from __future__ import annotations

import ast
import dataclasses
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from typing import Final, Literal

__all__ = [
    "ENTRY_POINT",
    "ENTRY_POINT_MAX_LINES",
    "MODULE_MAX_LINES",
    "PHASES_DIRECTORY",
    "STABLE_PROMPT_NAMES",
    "LayoutCode",
    "LayoutFinding",
    "LayoutStatus",
    "check_layout",
    "declared_phase_names",
    "declares_custom_runner",
    "layout_status",
    "phase_module_path",
]

#: The two outcomes of the ``layout`` validation category. There is no third.
LayoutStatus = Literal["pass", "warning"]

#: What a finding is about; stable identifiers for callers that group findings.
LayoutCode = Literal[
    "phase_module_missing",
    "phase_module_incomplete",
    "runner_defines_phase_prompts",
    "runner_defines_transition_tools",
    "runner_defines_gates",
    "file_too_large",
]

#: The package file the loader requires.
ENTRY_POINT: Final[str] = "runner.py"

#: The package directory that holds one module per phase.
PHASES_DIRECTORY: Final[str] = "phases"

#: ``runner.py`` longer than this is reported. It only warns.
ENTRY_POINT_MAX_LINES: Final[int] = 600

#: Any other file longer than this is reported. It only warns.
MODULE_MAX_LINES: Final[int] = 800

#: Names of the cache-stable prompt constants. They are stable text, not a
#: phase prompt, so the layout check leaves them alone and the prompt-cache
#: check requires each to be an immutable literal.
STABLE_PROMPT_NAMES: Final[frozenset[str]] = frozenset(
    {
        "CACHE_CONTRACT",
        "STABLE_SYSTEM_PROMPT",
        "STABLE_PROMPT",
        "WORKFLOW_CACHE_PROMPT",
    }
)

#: Keyword arguments that carry a phase prompt, on a PhaseSpec and on a turn.
_PROMPT_KEYWORDS: Final[frozenset[str]] = frozenset({"system_prompt", "system_prompt_override"})
_TURN_PROMPT_KEYWORDS: Final[frozenset[str]] = frozenset({"system_prompt"})

#: The decorator that marks a transition tool.
_TOOL_CONTROL: Final[str] = "tool_control"

#: ``gate``, ``_gate_assets``, ``assets_gate``: a runner-owned phase check.
_GATE_NAME: Final[re.Pattern[str]] = re.compile(r"(?:^|_)gates?(?:_|$)")

#: How many definition names one finding lists before it counts the rest.
_MAX_LISTED_NAMES: Final[int] = 8

#: How many of a large file's definitions its finding names.
_LARGEST_DEFINITIONS: Final[int] = 3

_FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef


@dataclasses.dataclass(frozen=True, slots=True)
class LayoutFinding:
    """One piece of layout advice about one file of a workflow package.

    :param code: What the finding is about.
    :param path: The package-relative file it concerns (the file to create, for
        a missing phase module).
    :param message: One line for the validation report.
    """

    code: LayoutCode
    path: str
    message: str

    def render(self) -> str:
        """Return the line shown in the report's warnings."""
        return f"layout: {self.message}"

    def to_evidence(self) -> dict[str, str]:
        """Return what the finding is about and where, without its prose."""
        return {"code": self.code, "path": self.path}


def layout_status(findings: Sequence[LayoutFinding]) -> LayoutStatus:
    """Return the ``layout`` category for *findings*: ``pass`` or ``warning``."""
    return "warning" if findings else "pass"


def phase_module_path(phase_name: str) -> str:
    """Return the package-relative module a phase called *phase_name* belongs in."""
    stem = re.sub(r"\W", "_", phase_name.strip()) or "_"
    if stem[0].isdigit():
        stem = f"_{stem}"
    return f"{PHASES_DIRECTORY}/{stem}.py"


def _parse(source: str) -> ast.Module | None:
    try:
        return ast.parse(source)
    except SyntaxError:
        return None


def _callee_name(call: ast.Call) -> str:
    func = call.func
    if isinstance(func, ast.Name):
        return func.id
    return func.attr if isinstance(func, ast.Attribute) else ""


def _functions(body: Iterable[ast.stmt]) -> Iterator[_FunctionNode]:
    for node in body:
        if isinstance(node, _FunctionNode):
            yield node


def declared_phase_names(sources: Mapping[str, str]) -> tuple[str, ...]:
    """Return the phase names *sources* declare as ``PhaseSpec(name="...")``.

    Used when a package cannot be imported and the plugin's own ``phases`` list
    is therefore unknown. Names built at run time are not seen.
    """
    names: list[str] = []
    for source in sources.values():
        tree = _parse(source)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or _callee_name(node) != "PhaseSpec":
                continue
            value: ast.expr | None = next(
                (keyword.value for keyword in node.keywords if keyword.arg == "name"),
                node.args[0] if node.args else None,
            )
            if (
                isinstance(value, ast.Constant)
                and isinstance(value.value, str)
                and value.value.strip()
                and value.value not in names
            ):
                names.append(value.value)
    return tuple(names)


def declares_custom_runner(sources: Mapping[str, str]) -> bool:
    """Return whether a class in *sources* defines its own ``build_runner``."""
    for source in sources.values():
        tree = _parse(source)
        if tree is None:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ClassDef) and any(
                member.name == "build_runner" for member in _functions(node.body)
            ):
                return True
    return False


def _listed(names: Sequence[str]) -> str:
    shown = ", ".join(names[:_MAX_LISTED_NAMES])
    hidden = len(names) - _MAX_LISTED_NAMES
    return f"{shown} and {hidden} more" if hidden > 0 else shown


def _counted(count: int, singular: str, plural: str = "") -> str:
    return f"{count} {singular}" if count == 1 else f"{count} {plural or singular + 's'}"


def _holds_text(node: ast.expr) -> bool:
    """Return whether *node* is prompt text written out in place.

    Prose has more than one word; a one-word string is an identifier or a
    version, not a prompt.
    """
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and len(node.value.split()) > 1
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _holds_text(node.left) and _holds_text(node.right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and not node.args:
        # "...".strip() and similar: still a literal.
        return _holds_text(node.func.value)
    return False


def _contains_text(node: ast.expr) -> bool:
    """Return whether *node* is, or is a collection that holds, prompt text."""
    if _holds_text(node):
        return True
    if isinstance(node, ast.Dict):
        return any(value is not None and _contains_text(value) for value in node.values)
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        return any(_contains_text(element) for element in node.elts)
    return False


def _assignments(body: Iterable[ast.stmt]) -> Iterator[tuple[str, ast.expr]]:
    for node in body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    yield target.id, node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
        ):
            yield node.target.id, node.value


def _phase_spec_label(call: ast.Call) -> str:
    name = next(
        (
            keyword.value.value
            for keyword in call.keywords
            if keyword.arg == "name"
            and isinstance(keyword.value, ast.Constant)
            and isinstance(keyword.value.value, str)
        ),
        "",
    )
    return f"PhaseSpec {name!r}" if name else "a PhaseSpec"


def _writes_prompt(call: ast.Call, keywords: frozenset[str]) -> bool:
    return any(keyword.arg in keywords and _holds_text(keyword.value) for keyword in call.keywords)


@dataclasses.dataclass(slots=True)
class _EntryPointScan:
    """What one pass over ``runner.py`` found that belongs to a phase."""

    named_prompts: list[str] = dataclasses.field(default_factory=list)
    inline_prompts: list[str] = dataclasses.field(default_factory=list)
    declared_prompts: list[str] = dataclasses.field(default_factory=list)
    gates: list[str] = dataclasses.field(default_factory=list)
    #: Every function with the decorator names used on it or inside it.
    decorated: list[tuple[str, frozenset[str]]] = dataclasses.field(default_factory=list)
    #: Local names bound to ``tool_control``; an import can sit in any function.
    control_names: set[str] = dataclasses.field(default_factory=lambda: {_TOOL_CONTROL})

    @property
    def prompts(self) -> list[str]:
        """Where prompt text is written out: constants, phase turns, PhaseSpecs."""
        return [*self.named_prompts, *self.inline_prompts, *self.declared_prompts]

    @property
    def transition_tool_factories(self) -> list[str]:
        """The functions that define a ``@tool_control`` callable or build one."""
        return [label for label, decorators in self.decorated if decorators & self.control_names]

    def read_shared(self, node: ast.AST) -> None:
        """Record what counts wherever it is written: imports and PhaseSpecs."""
        if isinstance(node, ast.ImportFrom):
            self.control_names.update(
                alias.asname or alias.name for alias in node.names if alias.name == _TOOL_CONTROL
            )
        elif (
            isinstance(node, ast.Call)
            and _callee_name(node) == "PhaseSpec"
            and _writes_prompt(node, _PROMPT_KEYWORDS)
        ):
            self.declared_prompts.append(f"the system_prompt_override of {_phase_spec_label(node)}")

    def read_function(self, function: _FunctionNode, label: str) -> None:
        """Record what *function*, and everything nested in it, defines."""
        if _GATE_NAME.search(function.name.lower()):
            self.gates.append(label)
        decorators: set[str] = set()
        writes_prompt = False
        for node in ast.walk(function):
            self.read_shared(node)
            if isinstance(node, _FunctionNode):
                for decorator in node.decorator_list:
                    target = decorator.func if isinstance(decorator, ast.Call) else decorator
                    if isinstance(target, ast.Name):
                        decorators.add(target.id)
                    elif isinstance(target, ast.Attribute) and target.attr == _TOOL_CONTROL:
                        decorators.add(_TOOL_CONTROL)
            elif isinstance(node, ast.Call) and _writes_prompt(node, _TURN_PROMPT_KEYWORDS):
                writes_prompt = True
        if writes_prompt:
            self.inline_prompts.append(f"the system_prompt in {label}()")
        if decorators:
            self.decorated.append((label, frozenset(decorators)))


def _scan_entry_point(tree: ast.Module) -> _EntryPointScan:
    """Read ``runner.py`` once: each of its nodes is visited a single time."""
    scan = _EntryPointScan()
    scopes: list[tuple[str, list[ast.stmt]]] = [("", tree.body)]
    # A top-level class is a scope of its own; its methods are labelled Class.method.
    scopes.extend(
        (f"{node.name}.", node.body) for node in tree.body if isinstance(node, ast.ClassDef)
    )
    for qualifier, body in scopes:
        for statement in body:
            if isinstance(statement, _FunctionNode):
                scan.read_function(statement, f"{qualifier}{statement.name}")
                continue
            if isinstance(statement, ast.ClassDef) and not qualifier:
                continue
            for name, value in _assignments([statement]):
                if (
                    "prompt" in name.lower()
                    and name not in STABLE_PROMPT_NAMES
                    and _contains_text(value)
                ):
                    scan.named_prompts.append(f"{qualifier}{name}")
            for node in ast.walk(statement):
                scan.read_shared(node)
    return scan


def _span(node: ast.stmt) -> int:
    first = node.lineno
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        first = min([first, *(decorator.lineno for decorator in node.decorator_list)])
    return (node.end_lineno or node.lineno) - first + 1


def _largest_definitions(tree: ast.Module) -> list[str]:
    """Return the longest definitions of *tree*, longest first."""
    sized: list[tuple[int, str]] = []
    for node in tree.body:
        if isinstance(node, _FunctionNode):
            sized.append((_span(node), node.name))
        elif isinstance(node, ast.ClassDef):
            methods = list(_functions(node.body))
            if not methods:
                sized.append((_span(node), node.name))
            sized.extend((_span(method), f"{node.name}.{method.name}") for method in methods)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            sized.extend((_span(node), name) for name, _value in _assignments([node]))
    # Longest first; equal lengths keep source order (sort is stable).
    sized.sort(key=lambda item: -item[0])
    return [f"{name} ({_counted(lines, 'line')})" for lines, name in sized[:_LARGEST_DEFINITIONS]]


class _Package:
    """A package's sources, each parsed at most once and only when a check needs it."""

    def __init__(self, sources: Mapping[str, str]) -> None:
        self.sources = sources
        self._trees: dict[str, ast.Module | None] = {}

    def tree(self, path: str) -> ast.Module | None:
        """Return the parsed module at *path*, or None when it does not parse."""
        if path not in self._trees:
            self._trees[path] = _parse(self.sources[path])
        return self._trees[path]


def _phase_module_findings(
    package: _Package, phase_names: Sequence[str]
) -> Iterator[LayoutFinding]:
    for phase_name in phase_names:
        path = phase_module_path(phase_name)
        if path not in package.sources:
            yield LayoutFinding(
                "phase_module_missing",
                path,
                f"phase {phase_name!r} has no module of its own; expected {path} "
                "(PROMPT, make_tools, run).",
            )
            continue
        tree = package.tree(path)
        if tree is not None and not any(
            function.name == "run" for function in _functions(tree.body)
        ):
            yield LayoutFinding(
                "phase_module_incomplete",
                path,
                f"{path} defines no run(runner, ctx, memory), so phase {phase_name!r} still "
                "runs from another file; move the phase's turn loop into it.",
            )


def _entry_point_findings(package: _Package) -> Iterator[LayoutFinding]:
    if ENTRY_POINT not in package.sources:
        return
    tree = package.tree(ENTRY_POINT)
    if tree is None:
        return
    scan = _scan_entry_point(tree)
    prompts = scan.prompts
    if prompts:
        yield LayoutFinding(
            "runner_defines_phase_prompts",
            ENTRY_POINT,
            f"{ENTRY_POINT} writes out {_counted(len(prompts), 'phase prompt')} "
            f"({_listed(prompts)}); move each to its phase module as PROMPT and refer to it "
            "from there.",
        )
    factories = scan.transition_tool_factories
    if factories:
        yield LayoutFinding(
            "runner_defines_transition_tools",
            ENTRY_POINT,
            f"{ENTRY_POINT} defines "
            f"{_counted(len(factories), 'transition-tool factory', 'transition-tool factories')} "
            f"({_listed(factories)}); move each to its phase module as make_tools(event, data).",
        )
    if scan.gates:
        yield LayoutFinding(
            "runner_defines_gates",
            ENTRY_POINT,
            f"{ENTRY_POINT} defines {_counted(len(scan.gates), 'gate')} ({_listed(scan.gates)}); "
            "move each to the phase module it checks as gate(runner, ctx), or to a shared "
            "module when several phases use it.",
        )


def _size_findings(package: _Package, *, is_package: bool) -> Iterator[LayoutFinding]:
    # The entry point first, then the other files by path.
    for path in sorted(
        package.sources, key=lambda item: (not (is_package and item == ENTRY_POINT), item)
    ):
        lines = len(package.sources[path].splitlines())
        entry_point = is_package and path == ENTRY_POINT
        limit = ENTRY_POINT_MAX_LINES if entry_point else MODULE_MAX_LINES
        if lines <= limit:
            continue
        tree = package.tree(path)
        largest = _largest_definitions(tree) if tree is not None else []
        advice = (
            f"the entry point is easier to repair and review under {limit:,} lines"
            if entry_point
            else f"a module is easier to repair and review under {limit:,} lines"
        )
        detail = f"; its largest definitions are {', '.join(largest)}" if largest else ""
        yield LayoutFinding(
            "file_too_large",
            path,
            f"{path} is {lines:,} lines ({advice}){detail}.",
        )


def check_layout(
    sources: Mapping[str, str],
    *,
    phase_names: Sequence[str],
    custom_runner: bool,
    package: bool,
) -> tuple[LayoutFinding, ...]:
    """Compare a workflow's files with the one-module-per-phase layout.

    :param sources: Python source by package-relative POSIX path
        (``runner.py``, ``phases/plan.py``). A single-file workflow has one
        entry, its file name.
    :param phase_names: The phases the plugin declares, in order.
    :param custom_runner: Whether the workflow ships its own runner. Phase
        modules hold a runner's per-phase code, so a declarative workflow, whose
        phases the generic runner drives, is only checked for file size.
    :param package: Whether the workflow is a directory with ``runner.py``. A
        single-file workflow has nowhere to put a phase module and is only
        checked for file size.
    :returns: The findings, in report order: phases without a module, phase
        code left in ``runner.py``, then large files. Empty when the layout
        holds. Never raises for a file that does not parse; such a file is
        reported by the checks that own syntax.

    A file is parsed only when a check needs its definitions (a phase module,
    ``runner.py``, a file past its size limit), and then once.
    """
    parsed = _Package(sources)
    findings: list[LayoutFinding] = []
    if package and custom_runner:
        findings.extend(_phase_module_findings(parsed, phase_names))
        findings.extend(_entry_point_findings(parsed))
    findings.extend(_size_findings(parsed, is_package=package))
    return tuple(findings)
