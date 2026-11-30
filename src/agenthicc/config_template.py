"""Generate a complete, inert TOML configuration template.

The project initializer deliberately creates a configuration file containing
only comments.  Keeping the template derived from the typed configuration
objects makes it harder for a new setting to be omitted from the onboarding
surface.  Dynamic tables (provider profiles, agents, workflows, and similar
user-named records) are represented by commented examples because their keys
cannot be known ahead of time.
"""

from __future__ import annotations

import dataclasses
import json
import math
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

from agenthicc.config import (
    AgenthiccConfig,
    AgentSettings,
    CloakBrowserSettings,
    PlaywrightSettings,
    ProviderProfile,
    RequestOptionSettings,
)

__all__ = ["build_commented_config_template"]


_HEADER: Final[tuple[str, ...]] = (
    "agenthicc project configuration template",
    "",
    "Every line in this file is commented intentionally. Uncomment only the",
    'settings you need. Secrets should use { env = "ENV_VAR" } references,',
    "not literal credentials. See docs/guides/configuration.md for details.",
    'extends = "path/to/base.toml"  # optional root-level inheritance',
)


def _literal(value: object) -> str:
    """Return a TOML-compatible literal for a supported default value."""

    if value is None:
        # TOML has no null literal.  An empty string is a safe, editable
        # placeholder for optional string/number settings and remains inert
        # until the caller removes the leading comment marker.
        return '""'
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        if math.isfinite(value):
            return repr(value)
        return '""'
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, Path):
        return json.dumps(str(value), ensure_ascii=False)
    if isinstance(value, Mapping):
        if not value:
            return "{}"
        pairs = ", ".join(
            f"{json.dumps(str(key), ensure_ascii=False)} = {_literal(item)}"
            for key, item in value.items()
        )
        return "{ " + pairs + " }"
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray)):
        return "[" + ", ".join(_literal(item) for item in value) + "]"
    return '""'


def _comment(lines: list[str], text: str = "") -> None:
    lines.append(f"# {text}" if text else "#")


def _section(lines: list[str], name: str) -> None:
    if lines and lines[-1] != "#":
        _comment(lines)
    _comment(lines, f"[{name}]")


def _field(lines: list[str], name: str, value: object, note: str = "") -> None:
    suffix = f"  # {note}" if note else ""
    _comment(lines, f"{name} = {_literal(value)}{suffix}")


def _dataclass_fields(
    lines: list[str], value: object, *, skip: frozenset[str] = frozenset()
) -> None:
    """Emit scalar fields from a dataclass instance as commented TOML."""

    if not dataclasses.is_dataclass(value) or isinstance(value, type):
        return
    for item in dataclasses.fields(value):
        name = item.name
        if name in skip or name.startswith("_"):
            continue
        default = object.__getattribute__(value, name)
        if dataclasses.is_dataclass(default):
            continue
        if isinstance(default, dict) and not default:
            # Empty maps are still real configuration options.  The caller
            # adds useful keyed examples for the known dynamic maps.
            _field(lines, name, default)
            continue
        if isinstance(default, list) and not default:
            _field(lines, name, default)
            continue
        _field(lines, name, default)


def _request_options(lines: list[str], prefix: str) -> None:
    _section(lines, f"{prefix}.request_options")
    _field(lines, "timeout_s", RequestOptionSettings().timeout_s, "optional")
    _comment(lines, "timeout = 60.0  # legacy alias for timeout_s")
    _field(lines, "max_retries", RequestOptionSettings().max_retries, "optional")
    _comment(lines, "sdk_max_retries = 2  # legacy alias for max_retries")
    _field(lines, "include_raw_response", False)
    _comment(lines, 'extra_headers = { "X-Trace" = { env = "TRACE_HEADER" } }')
    _comment(lines, 'extra_query = { format = "json" }')
    _comment(lines, "extra_body = { vendor_option = true }")
    _comment(lines, 'provider = { reasoning_effort = "none" }')


def _provider_profile(lines: list[str], prefix: str) -> None:
    _section(lines, f'{prefix}."profile-name"')
    _field(lines, "provider", "openai", "anthropic | openai | ollama | litellm | chatgpt")
    _field(lines, "model", "", "empty uses the provider default")
    _field(lines, "base_url", "", "HTTP(S) endpoint for compatible/self-hosted providers")
    _comment(lines, 'api_key = { env = "OPENAI_API_KEY" }')
    _field(lines, "api_key_env", "", "alternative to api_key = { env = ... }")
    _comment(lines, 'default_headers = { "Authorization" = { env = "AUTH_TOKEN" } }')
    _comment(
        lines,
        'session_header = "x-opencode-session"  # bind the stable session ID for OpenCode Go',
    )
    _comment(lines, "default_query = { }")
    _comment(lines, "client_options = { follow_redirects = true, http2 = true }")
    _field(
        lines, "timeout_s", ProviderProfile.__dataclass_fields__["timeout_s"].default, "optional"
    )
    _field(
        lines,
        "max_retries",
        ProviderProfile.__dataclass_fields__["max_retries"].default,
        "optional",
    )
    _field(
        lines,
        "temperature",
        ProviderProfile.__dataclass_fields__["temperature"].default,
        "optional",
    )
    _field(lines, "top_p", ProviderProfile.__dataclass_fields__["top_p"].default, "optional")
    _field(
        lines,
        "max_completion_tokens",
        ProviderProfile.__dataclass_fields__["max_completion_tokens"].default,
        "optional",
    )
    _field(lines, "protocol", "", "optional transport protocol hint")
    _comment(lines, "capabilities = { tools = true, streaming = true, thinking = true }")
    _request_options(lines, f'{prefix}."profile-name"')


def _mcp_server(lines: list[str]) -> None:
    _comment(lines, "[[tools.mcp_servers]]")
    _field(lines, "name", "server-name")
    _field(lines, "url", "https://example.invalid/mcp")
    _field(lines, "transport", "stdio", "stdio | ws | websocket | streamable | http")
    _field(lines, "token", "", "prefer ${ENV_VAR} or a secret-bearing environment")
    _field(lines, "auto_connect", True)
    _field(lines, "reconnect_attempts", 3)
    _field(lines, "reconnect_delay_seconds", 1.0)
    _field(lines, "metadata", {})


def _browser_section(lines: list[str], name: str, value: object) -> None:
    _section(lines, f"tools.{name}")
    if isinstance(value, (CloakBrowserSettings, PlaywrightSettings)):
        _dataclass_fields(lines, value)


def build_commented_config_template() -> str:
    """Return an exhaustive, fully commented project TOML template.

    The returned text is valid TOML with an empty data model because every
    section and assignment is prefixed with ``#``.  It includes all scalar
    settings represented by the typed configuration dataclasses plus examples
    for user-named tables and list-of-table configuration.
    """

    cfg = AgenthiccConfig()
    lines: list[str] = []
    for text in _HEADER:
        _comment(lines, text)

    _section(lines, "execution")
    _dataclass_fields(
        lines,
        cfg.execution,
        skip=frozenset(
            {
                "context_windows",
                "default_headers",
                "default_query",
                "client_options",
                "request_options",
            }
        ),
    )
    _comment(lines, 'default_headers = { "Authorization" = { env = "AUTH_TOKEN" } }')
    _comment(lines, "default_query = { }")
    _comment(lines, "client_options = { follow_redirects = true, http2 = true }")
    _request_options(lines, "execution")

    _section(lines, "providers")
    _comment(lines, '# Add one [providers."profile-name"] table per endpoint.')
    _provider_profile(lines, "providers")

    for name in (
        "behaviour",
        "ui",
        "loops",
        "tools",
        "security",
        "plugins",
        "skills",
        "instructions",
    ):
        value = object.__getattribute__(cfg, name)
        if name == "tools":
            _section(lines, "tools")
            _dataclass_fields(
                lines, value, skip=frozenset({"mcp_servers", "cloakbrowser", "playwright"})
            )
            _comment(lines, "allowed_tools = []  # legacy alias for allowed")
            _comment(lines, "denied_tools = []  # legacy alias for denied")
            _browser_section(lines, "cloakbrowser", value.cloakbrowser)
            _browser_section(lines, "playwright", value.playwright)
            _mcp_server(lines)
        elif name == "ui":
            _section(lines, "ui")
            _dataclass_fields(lines, value, skip=frozenset({"statusline_command"}))
            _section(lines, "ui.statusline")
            _comment(lines, 'command = ""  # replaces the status line\'s segments 3-7 (TUX-02)')
        else:
            _section(lines, name)
            _dataclass_fields(lines, value)

    _section(lines, "memory.context_windows")
    _comment(lines, "default = 200000  # fallback for unknown model IDs")
    _comment(lines, '"model-id" = 200000')

    _section(lines, "workflows")
    _field(lines, "max_stack_depth", cfg.workflow_stack_max_depth, "foreground call frames")

    _section(lines, "subagents")
    _field(lines, "default_model", "", "empty inherits the parent model")
    _field(lines, "default_effort", "", "empty inherits provider effort")
    _comment(
        lines,
        "default_context = 16000  # worker memory in tokens; omitted: the model's usable window",
    )
    _comment(lines, 'allowed_models = ["model-id", "openai/other-model"]')
    _field(lines, "allow_call_overrides", False)
    _comment(lines, 'provider_profiles = ["cheap-openai"]  # saved [providers.*] a task may name')
    _field(lines, "max_depth", 1, "workers cannot delegate at the default depth")
    _field(lines, "max_tasks", 64, "maximum tasks admitted by one pool")
    _field(lines, "max_concurrent", 16, "hard ceiling; spawn_subagents defaults to 16")
    _field(lines, "max_active_pools", 16, "process-wide active-pool ceiling")
    _field(lines, "max_workers", 32, "maximum worker count in one pool")
    _field(lines, "stop_grace_s", 5.0, "worker cleanup grace period")
    _field(lines, "isolation", "auto", "auto | worktree | shared: where file-changing workers run")
    _comment(lines, '[subagents.depth_limits."2"]')
    _comment(lines, "max_tasks = 12")
    _comment(lines, "max_concurrent = 4")
    _comment(lines, '[subagents.depth_tiers."2".reviewer]')
    _comment(lines, 'allowed_tools = ["read_file", "search_files"]')
    _comment(lines, 'allowed_models = ["model-id"]')

    _section(lines, "background")
    _field(lines, "enabled", True)
    _field(lines, "store_path", "")
    _field(lines, "max_workers", 4)
    _field(lines, "max_workers_per_project", 4)
    _field(lines, "queue_enabled", False)
    _field(lines, "max_queue_length", 100)
    _comment(lines, "max_workers_per_user = 4")
    _field(lines, "priority_aging_interval_s", 900.0)
    _field(lines, "dispatch_lease_s", 30.0)
    _field(lines, "cancel_grace_s", 5.0)
    _field(lines, "stale_after_s", 30.0)
    _field(lines, "wall_timeout_s", 0.0)
    _field(lines, "max_activity_bytes", 64_000)
    _field(lines, "trash_retention_days", 30)
    _field(lines, "terminals_enabled", True)
    _field(lines, "max_terminals", 4)
    _field(lines, "max_terminals_per_project", 8)
    _field(lines, "terminal_max_output_bytes", 64_000)
    _field(lines, "terminal_wall_timeout_s", 0.0)
    _field(lines, "terminal_cancel_grace_s", 5.0)
    _field(lines, "terminal_retention_days", 30)
    _field(
        lines,
        "idle_hold_enabled",
        True,
        "stay alive, idle, for a terminal or subagent pool the agent started, and wake it when it ends",
    )
    _field(
        lines,
        "idle_hold_max_s",
        3_600.0,
        "longest idle wait for the next terminal or pool to finish",
    )
    _field(lines, "idle_hold_max_wakes", 50, "most wake turns for finished terminals and pools")
    _section(lines, "background.manager")
    _field(lines, "refresh_interval_s", 0.25, "stat interval without native change notification")
    _field(lines, "maintenance_interval_s", 5.0, "probe interval for unwatchable workers")
    _field(lines, "activity_tail_bytes", 64_000)
    _field(lines, "frame_debounce_ms", 16)
    _field(lines, "max_in_flight_operations", 4)
    _field(lines, "metrics", False)

    _section(lines, "background.notifications")
    _field(lines, "local_enabled", False)
    _field(lines, "local_backend", "auto")
    _comment(
        lines,
        "Private-network destinations require allow_private_network=true in user-global config.",
    )
    _field(lines, "allow_private_network", False)
    _field(lines, "request_timeout_s", 5.0)
    _field(lines, "max_attempts", 5)
    _field(lines, "retry_base_delay_s", 1.0)
    _field(lines, "retry_max_delay_s", 300.0)
    _field(lines, "retry_rate_limits", False)
    _comment(
        lines,
        "Webhook targets are accepted only from user-global config or an explicitly selected --config file.",
    )
    _comment(lines, "[[background.notifications.webhooks]]")
    _comment(lines, 'name = "build-alerts"')
    _comment(lines, 'url = "https://hooks.example.invalid/agenthicc"')
    _comment(lines, 'secret_env = "AGENTHICC_WEBHOOK_SECRET"')
    _comment(
        lines,
        'events = ["completed", "failed", "waiting_approval", "waiting_input", "recovery_required"]',
    )

    _section(lines, "agents")
    _comment(lines, 'Use one [agents."agent-name"] table per configured agent role.')
    _section(lines, 'agents."agent-name"')
    _dataclass_fields(lines, AgentSettings())
    _comment(lines, 'skills = { allow = ["skill-name"], deny = ["other-skill"] }')
    _comment(lines, "skills_allow = []  # legacy alias for allowed_skills")
    _comment(lines, "skills_deny = []  # legacy alias for denied_skills")

    _section(lines, "workflows")
    _comment(lines, 'Use one [workflows."workflow-name"] table per workflow plugin.')
    _comment(lines, 'plan_model = ""')
    _comment(lines, 'execute_model = ""')
    _comment(lines, 'review_model = ""')
    _comment(lines, 'summary_model = ""')
    _comment(lines, "Workflow plugins may define additional typed parameters.")

    return "\n".join(lines) + "\n"
