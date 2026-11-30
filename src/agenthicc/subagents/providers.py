"""Letting a subagent run on another provider profile (SUBAGENT-30).

A worker normally reuses its parent's transport, so it can only use another
model of the *session* provider. A task may instead name a saved
``[providers.NAME]`` profile, and only when the operator listed that profile in
``subagents.provider_profiles``. This module is the one place that turns such a
name into something a worker can run on:

* :meth:`ProviderRouter.route` checks the name against the operator's list, the
  saved profile, its capabilities and whether its credential resolves, and
  returns a :class:`ProviderRoute` or a :class:`ProviderRefusal` with a stable
  code. A refusal names an environment variable at most, never a value.
* :meth:`ProviderRouter.transport` builds the profile's transport once.

The resolved credentials live in the route's execution settings and the
transport, in this process. They are never part of a task, a prompt, a tool
result, an event or a resume fingerprint: those carry only the profile name,
its provider and its model.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from agenthicc.config import AgenthiccConfig, ExecutionSettings

__all__ = ["ProviderCode", "ProviderRefusal", "ProviderRoute", "ProviderRouter"]

#: Why a profile cannot be used by a worker.
ProviderCode = Literal[
    "provider_not_allowed",
    "provider_unknown",
    "provider_unusable",
    "provider_credentials_missing",
]


@dataclass(frozen=True, slots=True)
class ProviderRefusal:
    """A profile a worker may not run on, with the stable reason."""

    code: ProviderCode
    message: str


@dataclass(frozen=True, slots=True, eq=False)
class ProviderRoute:
    """A saved profile resolved for workers: its provider, model and private settings."""

    profile: str
    provider: str
    model: str
    #: The profile's resolved execution settings. They hold credentials, so they
    #: are kept out of ``repr`` and read only through :meth:`provider_options`
    #: and the router's transport.
    execution: ExecutionSettings = field(repr=False)

    def provider_options(self) -> dict[str, object]:
        """The sampling and request options of *this* profile, never the session's.

        A worker on another provider must not carry the session profile's
        request options: they can hold that provider's headers and body fields.
        """
        return self.execution.subagent_provider_options()


class ProviderRouter:
    """Resolve the profiles an operator allowed workers to use, once per session."""

    def __init__(
        self,
        config: AgenthiccConfig,
        allowed: Sequence[str],
        *,
        conversation_id: str,
        environ: Mapping[str, str] | None = None,
    ) -> None:
        self._config = config
        self._allowed = tuple(dict.fromkeys(allowed))
        self._conversation_id = conversation_id
        self._environ = environ
        self._routes: dict[str, ProviderRoute] = {}
        self._transports: dict[str, object] = {}
        self._lock = threading.Lock()

    @property
    def allowed(self) -> tuple[str, ...]:
        """The profile names the operator allowed, in configuration order."""
        return self._allowed

    def route(self, profile: str) -> ProviderRoute | ProviderRefusal:
        """The route for *profile*, or why a worker may not run on it."""
        if profile not in self._allowed:
            listed = ", ".join(self._allowed) or "none"
            return ProviderRefusal(
                "provider_not_allowed",
                f"provider profile {profile!r} is not in subagents.provider_profiles "
                f"(allowed: {listed})",
            )
        cached = self._routes.get(profile)
        if cached is not None:
            return cached
        saved = self._config.providers.get(profile)
        if saved is None:
            return ProviderRefusal(
                "provider_unknown", f"provider profile {profile!r} is not a saved [providers] entry"
            )
        if saved.capabilities.get("tools") is False:
            return ProviderRefusal(
                "provider_unusable",
                f"provider profile {profile!r} declares capabilities.tools = false, so a worker "
                "cannot use its tools there",
            )
        from agenthicc.runners.model_switch import execution_for, model_choice
        from agenthicc.runners.preflight import credential_variable

        env = os.environ if self._environ is None else self._environ
        missing = credential_variable(self._config, saved.provider, profile, env)
        if missing:
            return ProviderRefusal(
                "provider_credentials_missing",
                f"provider profile {profile!r} has no credential: set {missing}",
            )
        choice = model_choice(self._config, saved.provider, saved.model, profile=profile)
        try:
            execution = execution_for(self._config, choice)
        except ValueError as exc:
            return ProviderRefusal(
                "provider_unusable", f"provider profile {profile!r} cannot be resolved: {exc}"[:240]
            )
        route = ProviderRoute(profile, saved.provider, choice.model, execution)
        self._routes[profile] = route
        return route

    def transport(self, route: ProviderRoute) -> object:
        """The route's transport, built on first use and then shared by its workers."""
        with self._lock:
            cached = self._transports.get(route.profile)
            if cached is None:
                from lauren_ai._module import _build_transport

                from agenthicc.config import build_llm_config

                cached = _build_transport(
                    build_llm_config(route.execution, conversation_id=self._conversation_id)
                )
                self._transports[route.profile] = cached
            return cached
