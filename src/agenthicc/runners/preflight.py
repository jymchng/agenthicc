"""The pre-flight check: can a turn succeed? (TUX-03)

Before the first prompt, :func:`check_session` looks at what a turn needs and
cannot provide on its own: a credential for the active provider, a model, a
workspace the agent may write to, and the tools agenthicc shells out to. It
answers from the configuration and the environment only: no request is sent,
no process is started, and a key is never read into a message.

The check is a pure function of its inputs (the working directory and ``PATH``
are inputs too), so ``agenthicc config show``, ``/status`` and the TUI's
start-up header call the same code and cannot disagree. Only a missing
credential is *blocking*: the TUI will not send a prompt the provider cannot
accept (see ``TUISession``); the other findings are warnings.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from agenthicc.config import AgenthiccConfig

__all__ = [
    "CredentialKind",
    "CredentialState",
    "PreflightCheck",
    "PreflightIssue",
    "active_credential_state",
    "background_use_refusal",
    "chatgpt_background_refusal",
    "check_credentials",
    "check_session",
    "credential_state",
    "describe_credential",
    "runs_on_chatgpt",
]

#: Credentials a provider's SDK accepts besides its API key.
_TOKEN_ENVVARS: Mapping[str, tuple[str, ...]] = {"anthropic": ("ANTHROPIC_AUTH_TOKEN",)}
#: Present in a project that runs commands in a sandboxed worktree environment.
_ENVIRONMENT_MANIFEST = Path(".agenthicc") / "environment.toml"


class PreflightCheck(StrEnum):
    """What a finding is about."""

    CREDENTIALS = "credentials"
    MODEL = "model"
    WORKSPACE = "workspace"
    TOOLS = "tools"


@dataclass(frozen=True, slots=True)
class PreflightIssue:
    """One thing that would make a turn fail or a feature degrade."""

    check: PreflightCheck
    #: What is wrong, as a sentence.
    message: str
    #: The one thing to do about it.
    fix: str
    #: A turn cannot succeed until this is fixed.
    blocking: bool = False
    severity: Literal["warning", "info"] = "warning"

    @property
    def text(self) -> str:
        """The notice's title: what is wrong, then what to do."""
        return f"{self.message} {self.fix}"


def check_session(
    config: AgenthiccConfig,
    env: Mapping[str, str],
    *,
    cwd: Path | None = None,
    mode: str = "",
) -> tuple[PreflightIssue, ...]:
    """Every finding for a session in *cwd* under *mode*, most urgent first.

    *env* supplies the credentials and ``PATH``; *mode* is the active mode's
    name (a read-only workspace is fine in ``Plan``). An empty tuple means
    nothing needs saying.
    """
    directory = cwd if cwd is not None else Path.cwd()
    found = (
        check_credentials(config, env),
        _check_model(config),
        _check_chatgpt_effort(config),
        _check_chatgpt_sampling(config),
        _check_workspace(directory, mode),
        *_check_tools(directory, env),
    )
    return tuple(issue for issue in found if issue is not None)


def _active_scope(config: AgenthiccConfig) -> tuple[str, str] | None:
    """``(provider, saved profile name)`` the session runs on, or ``None`` for a missing profile."""
    execution = config.execution
    profile_name = execution.profile.strip()
    profile = config.providers.get(profile_name) if profile_name else None
    if profile_name and profile is None:
        return None
    return (profile.provider if profile is not None else execution.provider), profile_name


def active_credential_state(
    config: AgenthiccConfig, env: Mapping[str, str]
) -> tuple[str, CredentialState] | None:
    """``(provider, state)`` for the provider the session runs on; ``None`` for a missing profile.

    What ``/status`` prints and what :func:`check_credentials` judges.
    """
    scope = _active_scope(config)
    if scope is None:
        return None
    provider, profile_name = scope
    return provider, credential_state(config, provider, profile_name, env)


def check_credentials(config: AgenthiccConfig, env: Mapping[str, str]) -> PreflightIssue | None:
    """A finding when the active provider has no credential that *env* can supply.

    See :func:`credential_state` for where a credential may come from. A provider
    that needs none, such as Ollama, never has a finding.
    """
    active = active_credential_state(config, env)
    if active is None:
        return PreflightIssue(
            PreflightCheck.CREDENTIALS,
            f"No provider profile named {config.execution.profile.strip()}.",
            "Fix [execution] profile, or run /model to pick another provider.",
            blocking=True,
        )
    provider, state = active
    if state.usable:
        return None
    profile_name = config.execution.profile.strip()
    suffix = f" (profile {profile_name})" if profile_name else ""
    message = (
        f"No usable credential for {provider}{suffix}. {state.detail}"
        if state.detail
        else f"No API key for {provider}{suffix}."
    )
    fix = f"{state.fix[:1].upper()}{state.fix[1:]}, or run /model to pick another provider."
    return PreflightIssue(PreflightCheck.CREDENTIALS, message, fix, blocking=True)


class CredentialKind(StrEnum):
    """Which kind of credential a provider has."""

    API_KEY = "api_key"
    #: A ChatGPT plan sign-in (PRD-268): a local record, not a key or an environment variable.
    CHATGPT_PLAN = "chatgpt_plan"
    KEYLESS = "keyless"
    MISSING = "missing"


@dataclass(frozen=True, slots=True)
class CredentialState:
    """What :func:`credential_state` found. Names where a credential comes from, never its value."""

    kind: CredentialKind
    #: Where it came from: an environment variable, ``configuration``, a sign-in label.
    #: For ``missing`` it names the variable that would resolve it.
    source: str = ""
    #: For ``missing``: the one thing to do, as a lower-case imperative phrase.
    fix: str = ""
    #: For ``missing``: why the credential cannot be used, one bounded sentence.
    detail: str = ""

    @property
    def usable(self) -> bool:
        """A request can be authenticated: the credential resolves or none is needed."""
        return self.kind is not CredentialKind.MISSING


def describe_credential(state: CredentialState) -> str:
    """One line saying what the credential is and where it comes from; never a secret."""
    match state.kind:
        case CredentialKind.API_KEY:
            return f"API key from {state.source}"
        case CredentialKind.CHATGPT_PLAN:
            return f"ChatGPT plan sign-in from {state.source}"
        case CredentialKind.KEYLESS:
            return "none needed"
        case CredentialKind.MISSING:
            return f"none; {state.fix}"


def _chatgpt_state(home: Path | None) -> CredentialState:
    """The ChatGPT plan sign-in (PRD-268 section 6.5), read from the local record only.

    ``chatgpt`` is never keyless and never needs an environment variable: it is usable
    only while signed in with plan usage enabled. The other four states (signed out,
    plan usage off, re-authentication required, and a device-code sign-in whose token has no
    inference route yet) are ``missing`` with the one fix each.
    The record is read through ``providers.chatgpt.state``, imported only here, so a
    session on another provider loads none of it.
    """
    from agenthicc.providers.chatgpt import gate
    from agenthicc.providers.chatgpt.state import (
        LOGIN_COMMAND,
        ChatGPTSignIn,
        chatgpt_status,
        store_for_home,
    )

    status = chatgpt_status(store_for_home(home))
    if status.state is ChatGPTSignIn.SIGNED_IN:
        return CredentialState(
            CredentialKind.CHATGPT_PLAN, f"ChatGPT plan ({status.account_label})"
        )
    if status.state is ChatGPTSignIn.PLAN_USAGE_DISABLED:
        return CredentialState(
            CredentialKind.MISSING,
            "chatgpt",
            f"enable plan usage when you sign in with `{LOGIN_COMMAND}`",
            detail="ChatGPT plan usage is off for this sign-in.",
        )
    if status.state is ChatGPTSignIn.INFERENCE_NOT_WIRED:
        return CredentialState(
            CredentialKind.MISSING,
            "chatgpt",
            f"run `{gate.DEVICE_CODE_PROBE_COMMAND}` from an agenthicc checkout",
            detail=gate.DEVICE_CODE_INFERENCE_REFUSAL,
        )
    sign_in = f"run `{status.login_command}`"
    if status.state is ChatGPTSignIn.REAUTHENTICATION_REQUIRED:
        return CredentialState(
            CredentialKind.MISSING, "chatgpt", sign_in, detail="Your ChatGPT session has ended."
        )
    return CredentialState(
        CredentialKind.MISSING, "chatgpt", sign_in, detail="You are not signed in to ChatGPT."
    )


def credential_state(
    config: AgenthiccConfig,
    provider: str,
    profile_name: str,
    env: Mapping[str, str],
    *,
    home: Path | None = None,
) -> CredentialState:
    """Where *provider*'s credential comes from under saved profile *profile_name*.

    The one answer to "is there a credential?" for the pre-flight, ``/model``, the model
    catalog, ``provider status`` and detached workers. It is a pure function of the
    configuration and *env* (and, for ``chatgpt``, the local sign-in record under *home*),
    and it never reads a secret.

    For a key-based provider the sources are the ones :meth:`ProviderProfile.resolve`
    and :meth:`ExecutionSettings.effective_api_key` apply: the profile's own ``api_key``
    (a literal or a ``SecretReference``) or ``api_key_env``; then the ``[execution]`` ones,
    for the active provider or for a profile that has none; then the provider's own
    variable (``PROVIDER_API_KEY_ENVVAR``, and ``ANTHROPIC_AUTH_TOKEN`` for anthropic).
    A provider with no such variable (Ollama) is ``keyless``; ``chatgpt`` never is. An empty
    variable counts as unset.

    The ``/model`` picker (``runners.model_switch``) asks the same question of each
    choice, so a provider is offered as available exactly when a turn on it would pass
    this check.
    """
    from agenthicc.config import PROVIDER_API_KEY_ENVVAR, SecretReference

    if provider == "chatgpt":
        return _chatgpt_state(home)
    default_variable = PROVIDER_API_KEY_ENVVAR.get(provider)
    if default_variable is None:
        return CredentialState(CredentialKind.KEYLESS, "none")
    execution = config.execution
    profile = config.providers.get(profile_name) if profile_name else None
    sources: list[tuple[str | SecretReference | None, str]] = []
    if profile is not None:
        sources.append((profile.api_key, profile.api_key_env))
    keyless_profile = profile is not None and profile.api_key is None and not profile.api_key_env
    if keyless_profile or (profile is None and provider == execution.provider):
        sources.append((execution.api_key or None, execution.api_key_env))
    for key, key_env in sources:
        if isinstance(key, SecretReference):
            return _from_variable(key.env, env)
        if key:
            return CredentialState(CredentialKind.API_KEY, "configuration")
        if key_env:
            return _from_variable(key_env, env)
    if env.get(default_variable):
        return CredentialState(CredentialKind.API_KEY, default_variable)
    for token in _TOKEN_ENVVARS.get(provider, ()):
        if env.get(token):
            return CredentialState(CredentialKind.API_KEY, token)
    return _from_variable(default_variable, env)


def _from_variable(variable: str, env: Mapping[str, str]) -> CredentialState:
    if env.get(variable):
        return CredentialState(CredentialKind.API_KEY, variable)
    return CredentialState(CredentialKind.MISSING, variable, f"set {variable}")


def _check_model(config: AgenthiccConfig) -> PreflightIssue | None:
    from agenthicc.config import PROVIDER_DEFAULT_MODELS

    execution = config.execution
    profile = config.providers.get(execution.profile.strip()) if execution.profile.strip() else None
    provider = profile.provider if profile is not None else execution.provider
    model = (
        (profile.model if profile is not None else "")
        or execution.model
        or PROVIDER_DEFAULT_MODELS.get(provider, "")
    )
    if model:
        return None
    return PreflightIssue(
        PreflightCheck.MODEL,
        f"No model is configured for {provider}.",
        "Set [execution] model, or run /model to pick one.",
        # The ChatGPT plan has no default model to fall back to (PRD-268 section 6.5).
        blocking=provider == "chatgpt",
    )


def runs_on_chatgpt(config: AgenthiccConfig) -> bool:
    """Whether the session's active provider is the ChatGPT plan (PRD-268)."""
    scope = _active_scope(config)
    return scope is not None and scope[0] == "chatgpt"


def chatgpt_background_refusal(*, home: Path | None = None) -> str:
    """Why the ChatGPT plan must not be used in the background, or ``""`` when it may.

    OpenAI's terms require express consent before background use (PRD-268 section 6.8). It is
    asked once, at sign-in; every background path (detached runs, resume and retry, schedules,
    ``/loop``, ``--headless``) reads the answer through this function or
    :func:`background_use_refusal`.
    """
    from agenthicc.providers.chatgpt.state import (
        LOGIN_COMMAND,
        background_consent_granted,
        store_for_home,
    )

    if background_consent_granted(store_for_home(home)):
        return ""
    return (
        "Background use of your ChatGPT plan is off. "
        f"Run `{LOGIN_COMMAND} --allow-background` to allow it."
    )


def background_use_refusal(config: AgenthiccConfig, *, home: Path | None = None) -> str:
    """:func:`chatgpt_background_refusal` for a session on *config*; another provider is never refused."""
    return chatgpt_background_refusal(home=home) if runs_on_chatgpt(config) else ""


def _check_chatgpt_effort(config: AgenthiccConfig) -> PreflightIssue | None:
    """A reasoning effort the plan route refuses is a blocking finding, never coerced (PRD-268)."""
    if not runs_on_chatgpt(config):
        return None
    from agenthicc.providers.chatgpt.policy import unsupported_effort

    reason = unsupported_effort(config.execution.effort)
    if not reason:
        return None
    return PreflightIssue(
        PreflightCheck.MODEL,
        reason,
        "Set a supported effort (/effort LEVEL, or --effort), or run /model to pick another provider.",
        blocking=True,
    )


def _check_chatgpt_sampling(config: AgenthiccConfig) -> PreflightIssue | None:
    """Say once that the plan route rejects ``temperature`` and ``top_p``; both are left out."""
    if not runs_on_chatgpt(config):
        return None
    execution = config.execution
    profile = execution._resolved_profile
    temperature = profile.temperature if profile is not None else execution.temperature
    top_p = profile.top_p if profile is not None else execution.top_p
    # 1.0 is ``[execution] temperature``'s default, which no provider needs to hear about.
    ignored = [
        name
        for name, set_by_user in (
            ("temperature", temperature is not None and temperature != 1.0),
            ("top_p", top_p is not None),
        )
        if set_by_user
    ]
    if not ignored:
        return None
    return PreflightIssue(
        PreflightCheck.MODEL,
        f"ChatGPT plan models do not accept {' or '.join(ignored)}; it is not sent.",
        "Remove it from the configuration to silence this.",
        severity="info",
    )


def _check_workspace(cwd: Path, mode: str) -> PreflightIssue | None:
    if mode.casefold() == "plan" or os.access(cwd, os.W_OK | os.X_OK):
        return None
    return PreflightIssue(
        PreflightCheck.WORKSPACE,
        f"{cwd} is not writable.",
        "Use /mode plan, or start agenthicc in a writable directory.",
    )


def _check_tools(cwd: Path, env: Mapping[str, str]) -> tuple[PreflightIssue | None, ...]:
    path = env.get("PATH", "")
    bubblewrap: PreflightIssue | None = None
    if (
        sys.platform.startswith("linux")
        and (cwd / _ENVIRONMENT_MANIFEST).is_file()
        and shutil.which("bwrap", path=path) is None
    ):
        bubblewrap = PreflightIssue(
            PreflightCheck.TOOLS,
            "Bubblewrap (bwrap) is not installed, so this project's environment commands cannot run.",
            "Install the bubblewrap package.",
        )
    ripgrep: PreflightIssue | None = None
    if shutil.which("rg", path=path) is None:
        ripgrep = PreflightIssue(
            PreflightCheck.TOOLS,
            "ripgrep (rg) is not installed, so file search uses the slower built-in scanner.",
            "Install ripgrep.",
            severity="info",
        )
    return bubblewrap, ripgrep
