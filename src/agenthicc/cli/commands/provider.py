"""``agenthicc provider``: sign in to, sign out of and inspect provider credentials (PRD-268).

``provider login`` and ``provider logout`` concern a provider with a sign-in of its own
(today only ``chatgpt``). ``provider status`` reports where a provider's credential comes
from (an environment variable, the configuration, or the ChatGPT plan sign-in); it prints
no token. The top-level ``login``, ``logout`` and ``whoami`` stay the agenthicc.ai account
commands (PRD-11). Every import of provider code is inside a handler, so the command group
costs nothing at startup.

``provider login chatgpt --device-code`` signs in with Codex's device-code flow, for a machine
with no browser (PRD-268 section 17). It stores the credential and stops there: no model list
is fetched and no session uses it, because where that token is accepted is not known yet
(:mod:`agenthicc.providers.chatgpt.gate`); the command says so and names the probe.

``provider login chatgpt`` ends by listing the account's models and saying how to select
the provider; it never writes configuration (PRD-268 D-12). It stays behind the Phase 0 gate
(:mod:`agenthicc.providers.chatgpt.gate`), which is passed.
"""

from __future__ import annotations

import asyncio
import os
import sys
from typing import TYPE_CHECKING

from agenthicc.cli.context import CLIContext
from agenthicc.cli.registry import optional_positionals

if TYPE_CHECKING:
    from agenthicc.providers.chatgpt.oauth import ChatGPTEndpoints

#: Providers these commands know how to manage.
_PROVIDERS = ("chatgpt",)
USAGE_URL = "https://chatgpt.com/settings/usage"
_FIRST_SIGN_IN_NOTICE = (
    "You're using your ChatGPT plan. Eligible usage in agenthicc uses your ChatGPT plan. "
    "Manage usage in your ChatGPT settings."
)
_CONSENT_PROMPT = (
    "Allow agenthicc to use your ChatGPT plan for background work "
    "(detached agents, schedules, loops, goal runs)? [y/N] "
)


def _fail(message: str) -> SystemExit:
    print(f"error: {message}", file=sys.stderr)
    return SystemExit(1)


def _require_known(provider: str) -> None:
    if provider not in _PROVIDERS:
        raise _fail(f"Unknown provider {provider!r}. Supported: {', '.join(_PROVIDERS)}.")


def _endpoints() -> ChatGPTEndpoints:
    """OpenAI's production endpoints; the one place a test substitutes a fake server."""
    from agenthicc.providers.chatgpt.oauth import default_endpoints

    return default_endpoints()


async def _ask(prompt: str) -> str:
    return await asyncio.to_thread(input, prompt)


async def _background_consent(allow_background: bool) -> bool:
    """The answer to the background-use question; the default is no (PRD-268 D-7)."""
    if allow_background:
        return True
    if not sys.stdin.isatty():
        print(
            "Background use of your ChatGPT plan is off. Re-run with --allow-background to allow it."
        )
        return False
    return (await _ask(_CONSENT_PROMPT)).strip().lower() in ("y", "yes")


async def provider_login(
    ctx: CLIContext,
    provider: str,
    no_browser: bool = False,
    new_account: bool = False,
    allow_background: bool = False,
    device_code: bool = False,
) -> None:
    """Sign in to PROVIDER with your own account (today: chatgpt).

    --device-code signs in with a one-time code you enter on any device with a browser
    (for a machine with none). It uses Codex's client registration, which is unofficial.
    """
    _require_known(provider)
    if device_code and (no_browser or new_account):
        raise _fail("--device-code cannot be combined with --no-browser or --new-account.")
    from agenthicc.providers.chatgpt import gate

    if not gate.PHASE_0_GATE_PASSED:
        raise _fail(gate.GATE_REFUSAL)

    from agenthicc.providers.chatgpt.errors import ChatGPTAuthError
    from agenthicc.providers.chatgpt.login import ChatGPTLogin
    from agenthicc.providers.chatgpt.store import ChatGPTStore

    consent = await _background_consent(allow_background)
    if device_code:
        await _device_login(consent)
        return
    read_pasted = None
    open_browser = None
    if no_browser:

        async def read_pasted() -> str:
            return await _ask("Paste the full callback address from your browser: ")

    else:
        import webbrowser

        open_browser = webbrowser.open
    flow = ChatGPTLogin(
        ChatGPTStore(),
        endpoints=_endpoints(),
        open_browser=open_browser,
        read_pasted_url=read_pasted,
    )
    try:
        result = await flow.run(new_account=new_account, background_consent=consent)
    except ChatGPTAuthError as exc:
        raise _fail(str(exc)) from exc
    label = result.email or f"...{result.client_id[-6:]}"
    if not result.plan_usage_enabled:
        print(
            f"Signed in to ChatGPT as {label}, but plan usage was not granted. "
            "ChatGPT plan usage stays off; run the command again and allow it, "
            "or use your own API key."
        )
        return
    print(f"Signed in to ChatGPT as {label}.")
    print(_FIRST_SIGN_IN_NOTICE)
    print(f"Background use: {'allowed' if result.background_consent else 'off'}.")
    await _print_models(result.client_id)
    print(
        'Select it with /model, or in the configuration: [execution] provider = "chatgpt" '
        'and model = "<slug from the list above>".'
    )


async def _device_login(consent: bool) -> None:
    """The device-code sign-in; stores the credential and says what is not wired."""
    from agenthicc.providers.chatgpt import gate
    from agenthicc.providers.chatgpt.device import ChatGPTDeviceLogin
    from agenthicc.providers.chatgpt.errors import ChatGPTAuthError
    from agenthicc.providers.chatgpt.store import ChatGPTStore

    flow = ChatGPTDeviceLogin(ChatGPTStore(), endpoints=_endpoints())
    try:
        result = await flow.run(background_consent=consent)
    except ChatGPTAuthError as exc:
        raise _fail(str(exc)) from exc
    label = result.email or f"...{result.client_id[-6:]}"
    print(f"Signed in to ChatGPT as {label} (device code).")
    print(f"Background use: {'allowed' if result.background_consent else 'off'}.")
    if not gate.DEVICE_CODE_INFERENCE_WIRED:
        print(gate.DEVICE_CODE_INFERENCE_REFUSAL)


def _models_url() -> str | None:
    """OpenAI's models endpoint (``None``); the one place a test substitutes a fake server."""
    return None


async def _print_models(client_id: str) -> None:
    """List the account's models (``slug  display name``); a failure is one line, not an error."""
    from agenthicc.runners.model_catalog import ModelCatalogError, list_chatgpt_models

    try:
        listed = await list_chatgpt_models(client_id, url=_models_url())
    except ModelCatalogError as exc:
        print(f"Could not list your ChatGPT models ({exc.text}); run /model later to retry.")
        return
    print("Models on your plan:")
    for model in listed:
        name = f"  ({model.display_name})" if model.display_name else ""
        print(f"  {model.slug}{name}")


async def provider_logout(ctx: CLIContext, provider: str, all_: bool = False) -> None:
    """Revoke and clear PROVIDER's saved sign-in (--all: every account on this machine)."""
    _require_known(provider)
    from agenthicc.providers.chatgpt.credentials import logout
    from agenthicc.providers.chatgpt.errors import ChatGPTAuthError
    from agenthicc.providers.chatgpt.store import ChatGPTStore

    store = ChatGPTStore()
    try:
        if all_:
            targets = store.client_ids()
        else:
            active = store.active_client_id()
            targets = (active,) if active else ()
        if not targets:
            print("Not signed in to ChatGPT.")
            return
        endpoints = _endpoints()
        for client_id in targets:
            result = await logout(store, client_id, endpoints=endpoints)
            tail = f"...{client_id[-6:]}"
            if not result.cleared:
                print(f"Account {tail}: nothing to sign out.")
            elif result.revocation_confirmed:
                print(f"Account {tail}: signed out and revoked.")
            else:
                print(
                    f"Account {tail}: signed out locally, but OpenAI did not confirm the "
                    "revocation. Disconnect agenthicc in ChatGPT under Settings > "
                    "Security and login."
                )
    except ChatGPTAuthError as exc:
        raise _fail(str(exc)) from exc


def _chatgpt_status() -> None:
    """The ChatGPT plan sign-in: state, account, background-use answer, usage link (PRD-268)."""
    from agenthicc.providers.chatgpt import gate
    from agenthicc.providers.chatgpt.state import ChatGPTSignIn, chatgpt_status
    from agenthicc.providers.chatgpt.store import ChatGPTStore

    status = chatgpt_status(ChatGPTStore())
    print(f"ChatGPT plan: {status.state.value.replace('_', ' ')}")
    if status.client_id:
        print(f"Account: {status.account_label} (client {status.client_id[-8:]})")
        if status.device_code:
            print("Sign-in: device code (Codex's client registration; unofficial)")
        print(f"Background use: {'allowed' if status.background_consent else 'off'}")
    if status.reason:
        print(f"Reason: {status.reason}")
    if status.state is ChatGPTSignIn.INFERENCE_NOT_WIRED:
        print(f"Fix: from an agenthicc checkout, run `{gate.DEVICE_CODE_PROBE_COMMAND}`")
    elif status.state is not ChatGPTSignIn.SIGNED_IN:
        print(f"Fix: run `{status.login_command}`")
    print(f"Manage usage: {USAGE_URL}")
    if status.state is not ChatGPTSignIn.INFERENCE_NOT_WIRED:
        print('Select it with /model, or [execution] provider = "chatgpt" and a model.')


@optional_positionals("provider")
def provider_status(ctx: CLIContext, provider: str = "") -> None:
    """Show where PROVIDER's credential comes from (default: the active provider)."""
    if provider.lower() == "chatgpt":
        _chatgpt_status()
        return
    from agenthicc.config import SUPPORTED_PROVIDERS, load_config
    from agenthicc.runners.preflight import CredentialKind, credential_state, describe_credential

    cfg = ctx.config or load_config(
        cli_overrides=list(ctx.set_overrides),
        cli_secret_overrides=list(ctx.set_secret_overrides),
        config_path=ctx.config_path,
    )
    execution = cfg.execution
    saved = cfg.providers.get(execution.profile.strip()) if execution.profile.strip() else None
    chosen = (provider or (saved.provider if saved is not None else execution.provider)).lower()
    if chosen not in SUPPORTED_PROVIDERS:
        raise SystemExit(
            f"Unknown provider {provider!r}. Choose one of: {', '.join(SUPPORTED_PROVIDERS)}."
        )
    if chosen == "chatgpt":
        _chatgpt_status()
        return
    # A saved profile's own settings apply only to the provider it is for.
    profile_name = (
        execution.profile.strip() if saved is not None and saved.provider == chosen else ""
    )
    state = credential_state(cfg, chosen, profile_name, os.environ)
    print(f"Provider:    {chosen}" + (f" (profile {profile_name})" if profile_name else ""))
    print(f"Credential:  {state.kind.value}")
    if state.kind is CredentialKind.MISSING:
        print(f"             {describe_credential(state)}")
    elif state.kind is not CredentialKind.KEYLESS:
        print(f"Source:      {state.source}")
