"""CLIContext and CLIFlags — typed CLI state injected into command handlers (PRD-79)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from agenthicc.config import AgenthiccConfig


@dataclass(frozen=True)
class CLIFlags:
    """Ephemeral security and behaviour flags — intentionally NOT settable in TOML.

    These must be typed explicitly on every invocation; there is no path for
    silent persistence.  Runtime components read them via AppState.cli_flags.
    """

    dangerously_skip_permissions: bool = False
    #: ``--debug``: stray stderr and warnings stay on the screen instead of
    #: going to the session's diagnostics log (TUX-08).
    debug: bool = False
    # future: dry_run, offline, no_telemetry …


@dataclass(frozen=True)
class CLIContext:
    """All context needed for a single CLI invocation.

    Injected into command handlers by annotation type (not by parameter name).
    """

    resume_id: str | None = None
    headless: bool = False
    config_path: str | None = None
    set_overrides: tuple[str, ...] = ()
    set_secret_overrides: tuple[str, ...] = ()
    flags: CLIFlags = field(default_factory=CLIFlags)
    record_cassette: str | None = None
    continue_session: bool = False
    workflow_name: str | None = None
    mode_name: str | None = None
    #: The primary agent to start with (``--agent``, AGX-09).
    agent_name: str | None = None
    #: ``--effort``: the reasoning effort for this process's top-level turns, in its
    #: stored form (a ladder value or ``custom:<string>``), validated when parsed.
    #: A per-process default that is never written to the configuration (PRD-267).
    effort: str | None = None
    goal: str | None = None
    goal_priority: str = "normal"
    detach: bool = False
    json_output: bool = False
    # The validated snapshot used while parsing this invocation.  Normal
    # runners pass it into session construction so configuration is not parsed
    # a second time.  It remains optional for embedders using the old shape.
    config: "AgenthiccConfig | None" = None
