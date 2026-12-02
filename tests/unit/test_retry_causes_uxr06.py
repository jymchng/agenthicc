"""UXR-06: a failed provider call says why, how long it will keep trying, and stops when it cannot help.

The words of the live retry line and the failure notice, and the pure pieces under them:
the cause a retry names (provider-step retries included), the host it went to, the bound of
the episode, the rejected-key notice, the Retry-After header and the episode's wall-clock
window. The whole-turn behaviour is in ``tests/integration/test_retry_uxr06.py``.
"""

from __future__ import annotations

import errno
import socket
import ssl
import time
from dataclasses import replace

import anthropic
import httpx
import pytest
from rich.text import Text

from agenthicc.config import ExecutionSettings, UISettings, _dict_to_config
from agenthicc.runners.failure_kinds import (
    NETWORK_CONNECT_REASONS,
    FailureKind,
    FailureProbe,
    base_url_host,
    classify_turn_failure,
    failure_copy,
    failure_host,
    network_reason,
    request_failure,
)
from agenthicc.runners.retry import RetryWindow, _retry_after_seconds, retry_time_left
from agenthicc.tui.conversation_store import AppState, ConversationEvent, RetryNotice
from agenthicc.tui.retry_episode import (
    RETRY_EPISODE_KIND,
    RetryCause,
    RetryFolder,
    cause_of_kind,
    fold_retry_events,
    live_forms,
    retry_announcement,
    retry_bound,
    retry_cause,
    retry_heading,
    retry_state_text,
    step_retry_text,
    summary_text,
)
from agenthicc.tui.workspace.running_rows import retry_row

pytestmark = pytest.mark.unit

_T0 = 1_767_243_843.0


# ── the heading: every cause ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("cause", "status", "host", "network", "expected"),
    [
        (RetryCause.RATE_LIMITED, 429, "", "", "Rate limited by anthropic (HTTP 429)"),
        (RetryCause.OVERLOADED, 529, "", "", "anthropic is overloaded (HTTP 529)"),
        (RetryCause.OVERLOADED, 503, "", "", "anthropic is overloaded (HTTP 503)"),
        (RetryCause.OVERLOADED, 500, "", "", "Server error from anthropic (HTTP 500)"),
        (RetryCause.OVERLOADED, 502, "", "", "Server error from anthropic (HTTP 502)"),
        (RetryCause.OVERLOADED, None, "", "", "anthropic is overloaded"),
        (RetryCause.TIMEOUT, 504, "", "", "anthropic did not answer in time (HTTP 504)"),
        (RetryCause.TIMEOUT, None, "", "", "anthropic did not answer in time"),
        (RetryCause.REJECTED, 401, "", "", "Request rejected by anthropic (HTTP 401)"),
        (RetryCause.REJECTED, 403, "", "", "Request rejected by anthropic (HTTP 403)"),
        (
            RetryCause.NETWORK,
            None,
            "127.0.0.1:9",
            "connection refused",
            "Cannot connect to 127.0.0.1:9 (connection refused)",
        ),
        (
            RetryCause.NETWORK,
            None,
            "nope.invalid",
            "host not found",
            "Cannot connect to nope.invalid (host not found)",
        ),
        (
            RetryCause.NETWORK,
            None,
            "api.anthropic.com",
            "TLS handshake failed",
            "Cannot connect to api.anthropic.com (TLS handshake failed)",
        ),
        (
            RetryCause.NETWORK,
            None,
            "api.anthropic.com",
            "connection reset",
            "Lost connection to api.anthropic.com (connection reset)",
        ),
        (RetryCause.NETWORK, None, "api.anthropic.com", "", "Cannot connect to api.anthropic.com"),
        (RetryCause.NETWORK, None, "", "", "Network issue reaching anthropic"),
        (RetryCause.UNKNOWN, None, "", "", "Request to anthropic failed"),
    ],
)
def test_every_cause_names_itself_its_status_and_its_host(
    cause: RetryCause, status: int | None, host: str, network: str, expected: str
) -> None:
    assert retry_heading(cause, "anthropic", status, host=host, network=network) == expected


def test_the_generic_heading_is_the_heading_of_an_unclassified_failure_and_nothing_else() -> None:
    generic = {
        cause
        for cause in RetryCause
        if retry_heading(cause, "anthropic").startswith("Request to anthropic failed")
    }
    assert generic == {RetryCause.UNKNOWN}


def test_the_connection_reasons_are_the_ones_that_mean_it_was_never_made() -> None:
    assert NETWORK_CONNECT_REASONS == {
        "connection refused",
        "host not found",
        "TLS handshake failed",
        "network unreachable",
    }


def test_the_state_text_puts_the_quick_retries_inside_the_attempt_and_drops_quick_when_slow() -> (
    None
):
    state = retry_state_text(
        RetryCause.OVERLOADED,
        provider="anthropic",
        status_code=500,
        attempt=3,
        max_retries=10,
        quick_retries=2,
    )
    assert state == "Server error from anthropic (HTTP 500) · attempt 3 of 10 (2 quick retries)"
    slow = retry_state_text(
        RetryCause.OVERLOADED,
        provider="anthropic",
        status_code=500,
        attempt=3,
        max_retries=10,
        quick_retries=2,
        slow=True,
    )
    assert slow.endswith("attempt 3 of 10 (2 retries)")
    # Before the first transport retry the quick retries stand alone.
    alone = retry_state_text(RetryCause.OVERLOADED, provider="x", quick_retries=1)
    assert alone == "x is overloaded · 1 quick retry"


# ── the cause a retry event records ──────────────────────────────────────────


def test_a_retry_event_that_records_its_cause_is_read_as_recorded() -> None:
    assert retry_cause("system", {"cause": "overloaded"}) is RetryCause.OVERLOADED
    assert retry_cause("network_retry", {"cause": "network", "status_code": 500}) is (
        RetryCause.NETWORK
    )
    # An older log has the status and the reason only.
    assert retry_cause("network_retry", {"status_code": 500}) is RetryCause.OVERLOADED
    assert retry_cause("network_retry", {"reason": "Request timed out"}) is RetryCause.TIMEOUT
    assert retry_cause("system", {}) is RetryCause.UNKNOWN
    assert retry_cause("provider_recovery_retry", {"cause": "unknown"}) is RetryCause.REJECTED
    assert retry_cause("system", {"cause": "not a cause"}) is RetryCause.UNKNOWN


def test_the_failure_kinds_a_retry_can_have_map_to_a_cause_and_the_others_to_unknown() -> None:
    assert cause_of_kind(FailureKind.REJECTED_CREDENTIALS) is RetryCause.REJECTED
    assert cause_of_kind(FailureKind.NETWORK) is RetryCause.NETWORK
    assert cause_of_kind(FailureKind.OVERLOADED) is RetryCause.OVERLOADED
    assert cause_of_kind(FailureKind.INTERNAL) is RetryCause.UNKNOWN
    assert cause_of_kind(FailureKind.CONTEXT_TOO_LONG) is RetryCause.UNKNOWN


def _step(number: int, at: float, **fields: object) -> ConversationEvent:
    return ConversationEvent(
        f"s{number}-{at}", "system", {"text": step_retry_text(number, 10), **fields}, at
    )


def test_provider_step_retries_carry_their_cause_status_and_host_into_the_episode() -> None:
    """FR-1: an episode of quick retries alone names why, not ``Request to X failed``."""
    fields: dict[str, object] = {
        "cause": "overloaded",
        "status_code": 500,
        "host": "api.anthropic.com",
    }
    events = [
        _step(1, _T0, **fields),
        _step(2, _T0 + 1, **fields),
        ConversationEvent("t", "text", {"text": "answer"}, _T0 + 3),
    ]
    folded = [e for e in fold_retry_events(events) if e.kind == RETRY_EPISODE_KIND]
    episode = folded[0].payload["episode"]
    assert (episode.cause, episode.status_code, episode.host) == (
        RetryCause.OVERLOADED,
        500,
        "api.anthropic.com",
    )
    # The row names the cause without the status; the status still chooses the words.
    assert summary_text(episode, sep="·").startswith("Server error · recovered after 2 quick")


def test_a_network_episode_keeps_the_host_and_the_reason_of_its_latest_failure() -> None:
    first = {"cause": "network", "host": "127.0.0.1:9", "network": "connection refused"}
    events = [
        _step(1, _T0, **first),
        ConversationEvent(
            "n1",
            "network_retry",
            {
                "attempt": 1,
                "max_retries": 10,
                "delay_s": 1.0,
                "reason": "Connection interrupted",
                **first,
            },
            _T0 + 2,
        ),
        _step(1, _T0 + 4, **first),
        ConversationEvent("t", "text", {"text": "answer"}, _T0 + 8),
    ]
    episode = next(
        e.payload["episode"] for e in fold_retry_events(events) if e.kind == RETRY_EPISODE_KIND
    )
    assert episode.attempts[0].host == "127.0.0.1:9"
    assert (episode.host, episode.network) == ("127.0.0.1:9", "connection refused")
    assert summary_text(episode, sep="·").startswith(
        "Cannot connect to 127.0.0.1:9 · recovered after"
    )


# ── one failure, one notice (FR-5, acceptance 4) ─────────────────────────────


def _transport_event(attempt: int, at: float) -> ConversationEvent:
    payload: dict[str, object] = {
        "attempt": attempt,
        "max_retries": 10,
        "delay_s": 2.0,
        "reason": "Provider temporarily unavailable",
        "detail": "",
        "status_code": 500,
        "cause": "overloaded",
    }
    return ConversationEvent(f"n{attempt}", "network_retry", payload, at)


def test_an_episode_that_recovers_leaves_its_row_and_one_that_fails_leaves_none() -> None:
    retries = [_transport_event(n, _T0 + n * 3) for n in range(1, 4)]
    recovered = [*retries, ConversationEvent("t", "text", {"text": "back"}, _T0 + 30)]
    failed = [
        *retries,
        ConversationEvent(
            "e",
            "error",
            {"kind": "overloaded", "message": "x is overloaded; gave up.", "provider": "x"},
            _T0 + 30,
        ),
        ConversationEvent("c", "turn_complete", {"failed": True}, _T0 + 31),
    ]
    assert [e.kind for e in fold_retry_events(recovered)] == [RETRY_EPISODE_KIND, "text"]
    assert [e.kind for e in fold_retry_events(failed)] == ["error", "turn_complete"]
    # A turn that failed without an ``error`` event of its own leaves none either.
    bare = [*retries, ConversationEvent("c", "turn_complete", {"failed": True}, _T0 + 31)]
    assert [e.kind for e in fold_retry_events(bare)] == ["turn_complete"]
    # A stop by the user is not a failure: it keeps its row.
    stopped = [*retries, ConversationEvent("c", "turn_complete", {"interrupted": True}, _T0 + 31)]
    assert [e.kind for e in fold_retry_events(stopped)] == [RETRY_EPISODE_KIND, "turn_complete"]


def test_a_live_folder_prints_no_row_for_a_failed_episode() -> None:
    folder = RetryFolder(provider=lambda: "x")
    shown: list[ConversationEvent] = []
    for event in (_transport_event(1, _T0), _transport_event(2, _T0 + 3)):
        shown.extend(folder.feed(event))
    assert shown == [] and folder.open
    error = ConversationEvent("e", "error", {"kind": "overloaded", "provider": "x"}, _T0 + 9)
    assert [e.kind for e in folder.feed(error)] == ["error"] and not folder.open


# ── the live line: the bound and the key ─────────────────────────────────────


def _notice(**changes: object) -> RetryNotice:
    values: dict[str, object] = {
        "cause": RetryCause.OVERLOADED,
        "provider": "anthropic",
        "status_code": 500,
        "attempt": 3,
        "max_retries": 10,
        "quick_retries": 0,
        "seconds_left": 4,
        "next_try_at": _T0,
        "delay_s": 4.0,
        "gives_up_at": _T0 + 480.0,
    }
    values.update(changes)
    return RetryNotice(**values)  # type: ignore[arg-type]


def _ticking(**changes: object) -> RetryNotice:
    """A notice whose ceiling is eight minutes from the real clock the row reads."""
    return _notice(gives_up_at=time.time() + 479.5, **changes)


def test_the_live_line_states_cause_attempt_wait_bound_and_key() -> None:
    state = AppState.create()
    text = Text.from_markup(retry_row(state, _ticking(), 130)).plain
    assert text.startswith(
        "⟳ Server error from anthropic (HTTP 500) · attempt 3 of 10 · next try in 4s"
    )
    assert text.endswith("· gives up in 8m · Esc stops")


def test_the_bound_reads_minutes_then_seconds_and_no_time_limit_when_there_is_no_ceiling() -> None:
    notice = _notice()
    assert retry_bound(notice, ticking=True, now=_T0) == "gives up in 8m"
    assert retry_bound(notice, ticking=True, now=_T0 + 420) == "gives up in 1m"
    assert retry_bound(notice, ticking=True, now=_T0 + 450) == "gives up in 30s"
    assert retry_bound(notice, ticking=True, now=_T0 + 9_999) == "gives up in 0s"
    assert retry_bound(_notice(gives_up_at=0.0), ticking=True, now=_T0) == "no time limit"
    quiet = retry_bound(notice, ticking=False, now=_T0)
    assert quiet.startswith("gives up at ") and quiet.endswith(("AM", "PM"))


def test_the_quick_word_goes_when_the_wait_is_longer_than_ten_seconds() -> None:
    short = live_forms(_notice(quick_retries=2, delay_s=4.0), now=_T0)[0]
    long = live_forms(_notice(quick_retries=2, delay_s=64.0, seconds_left=60), now=_T0)[0]
    assert "(2 quick retries)" in short
    assert "(2 retries)" in long and "quick" not in long


def test_a_narrow_terminal_drops_the_key_the_provider_the_status_the_bound_then_the_attempt() -> (
    None
):
    forms = live_forms(_notice(quick_retries=2), stop_hint="Esc stops", now=_T0)
    assert forms == (
        "Server error from anthropic (HTTP 500) · attempt 3 of 10 (2 quick retries) "
        "· next try in 4s · gives up in 8m · Esc stops",
        "Server error from anthropic (HTTP 500) · attempt 3 of 10 (2 quick retries) "
        "· next try in 4s · gives up in 8m",
        "Server error (HTTP 500) · attempt 3 of 10 (2 quick retries) "
        "· next try in 4s · gives up in 8m",
        "Server error · attempt 3 of 10 (2 quick retries) · next try in 4s · gives up in 8m",
        "Server error · attempt 3 of 10 · next try in 4s · gives up in 8m",
        "Server error · attempt 3 of 10 · next try in 4s",
        "Server error · next try in 4s",
        "next try in 4s",
    )
    assert all("next try in 4s" in form for form in forms)


def test_the_cause_and_the_bound_survive_to_the_widths_a_terminal_has() -> None:
    state = AppState.create()
    for cols in (60, 80, 100, 110):
        row = Text.from_markup(retry_row(state, _ticking(quick_retries=2), cols)).plain
        assert len(row) <= cols
        assert "Server error" in row and "attempt 3 of 10" in row, (cols, row)


def test_a_network_failure_line_names_the_host_and_the_reason() -> None:
    notice = _notice(
        cause=RetryCause.NETWORK,
        status_code=None,
        attempt=5,
        seconds_left=14,
        host="127.0.0.1:9",
        network="connection refused",
    )
    forms = live_forms(notice, stop_hint="Esc stops", now=_T0)
    assert forms[0] == (
        "Cannot connect to 127.0.0.1:9 (connection refused) · attempt 5 of 10 "
        "· next try in 14s · gives up in 8m · Esc stops"
    )
    # The host stays when the reason is dropped for room.
    assert any(form.startswith("Cannot connect to 127.0.0.1:9 · attempt 5") for form in forms)


def test_without_animation_the_bound_is_a_time_of_day_so_the_line_holds_still() -> None:
    state = AppState.create()
    state.ui.set(UISettings(reduced_motion=True))
    row = Text.from_markup(retry_row(state, _ticking(), 160)).plain
    assert " · gives up at " in row and "gives up in" not in row
    first = Text.from_markup(retry_row(state, _ticking(seconds_left=3), 160)).plain
    later = Text.from_markup(retry_row(state, _ticking(seconds_left=1), 160)).plain
    assert first == later
    heard = retry_announcement(_notice())
    assert heard.startswith("Server error from anthropic. Attempt 3 of 10. Gives up at ")
    assert retry_announcement(_notice(gives_up_at=0.0)).endswith("No time limit.")


def test_a_step_retry_takes_the_number_of_the_try_it_is_inside_and_its_own_cause() -> None:
    conv = AppState.create().conversation
    conv.begin_turn("agent", "t1")
    conv.begin_step_retry(
        1.0,
        attempt=1,
        max_retries=10,
        cause=RetryCause.OVERLOADED,
        provider="anthropic",
        status_code=500,
        gives_up_at=_T0,
    )
    notice = conv.retry()
    assert notice is not None
    assert (notice.attempt, notice.max_retries, notice.quick_retries) == (1, 10, 1)
    assert (notice.cause, notice.status_code, notice.gives_up_at) == (
        RetryCause.OVERLOADED,
        500,
        _T0,
    )
    conv.begin_step_retry(
        2.0, attempt=1, max_retries=10, cause=RetryCause.UNKNOWN, provider="anthropic"
    )
    again = conv.retry()
    assert again is not None and again.quick_retries == 2
    # A retry that does not know why keeps the cause the episode had.
    assert (again.cause, again.status_code) == (RetryCause.OVERLOADED, 500)
    conv.begin_retry(1, 10, 2.0, cause=RetryCause.OVERLOADED, provider="anthropic", status_code=500)
    conv.begin_step_retry(
        1.0, attempt=2, max_retries=10, cause=RetryCause.OVERLOADED, provider="anthropic"
    )
    after = conv.retry()
    assert after is not None and (after.attempt, after.quick_retries) == (2, 1)


# ── the failure notice: which key, which profile (FR-4) ──────────────────────


def test_a_rejected_key_names_the_variable_and_the_profile() -> None:
    copy = failure_copy(
        FailureKind.REJECTED_CREDENTIALS,
        provider="anthropic",
        profile="default",
        key_source="ANTHROPIC_API_KEY",
    )
    assert copy.message == "anthropic rejected the API key (ANTHROPIC_API_KEY, profile default)."
    assert copy.action.hint == "Set a valid key, or run /model to use another provider."
    assert copy.action.commands == ("/model",)


def test_a_rejected_key_names_a_saved_profile_and_a_configured_key() -> None:
    named = failure_copy(
        FailureKind.REJECTED_CREDENTIALS,
        provider="openai",
        profile="work",
        key_source="WORK_OPENAI_KEY",
    )
    assert named.message == "openai rejected the API key (WORK_OPENAI_KEY, profile work)."
    configured = failure_copy(
        FailureKind.REJECTED_CREDENTIALS,
        provider="openai",
        profile="work",
        key_source="configured key",
    )
    assert configured.message == "openai rejected the API key (configured key, profile work)."


def test_a_rejected_key_falls_back_to_the_providers_own_variable() -> None:
    copy = failure_copy(FailureKind.REJECTED_CREDENTIALS, provider="openai")
    assert copy.message == "openai rejected the API key (OPENAI_API_KEY, profile default)."
    # A provider that takes no key has no variable to name, and the profile still shows.
    keyless = failure_copy(FailureKind.REJECTED_CREDENTIALS, provider="ollama", profile="home")
    assert keyless.message == "ollama rejected the API key (profile home)."


def test_the_gave_up_clause_still_joins_the_rejected_key_notice() -> None:
    copy = failure_copy(
        FailureKind.REJECTED_CREDENTIALS,
        provider="anthropic",
        profile="default",
        key_source="ANTHROPIC_API_KEY",
        gave_up="gave up after 1 attempt over 1s (2 requests)",
    )
    assert copy.message == (
        "anthropic rejected the API key (ANTHROPIC_API_KEY, profile default); "
        "gave up after 1 attempt over 1s (2 requests)."
    )


# ── redaction: the host is shown, the user information never (FR-7) ─────────


def test_a_base_url_shows_its_host_and_port_and_nothing_else() -> None:
    assert base_url_host("http://user:secret@host.example:9/v1?key=hunter2") == "host.example:9"
    assert base_url_host("https://api.anthropic.com") == "api.anthropic.com"
    assert base_url_host("https://api.anthropic.com:443/v1") == "api.anthropic.com:443"
    assert base_url_host("user:secret@host.example:9") == "host.example:9"
    assert base_url_host("http://[::1]:8080/") == "[::1]:8080"
    assert base_url_host("") == ""
    assert base_url_host("http://host:notaport/") == ""
    for hostile in ("http://user:secret@/v1", "not a url at all", "http://exa mple/"):
        shown = base_url_host(hostile)
        assert "secret" not in shown and " " not in shown


def test_a_request_that_carried_credentials_in_its_url_never_shows_them() -> None:
    request = httpx.Request("POST", "http://user:secret@127.0.0.1:9/v1/messages?api_key=hunter2")
    error = httpx.ConnectError("All connection attempts failed", request=request)
    shown = failure_host(error)
    assert shown == "127.0.0.1:9"
    failure = request_failure(error, "anthropic", "http://other:secret@fallback:1/v1")
    assert failure.host == "127.0.0.1:9"
    assert "secret" not in repr(failure) and "hunter2" not in repr(failure)
    # With no request on the exception, the configured URL is reduced the same way.
    bare = httpx.ConnectError("boom")
    fallback = request_failure(bare, "anthropic", "http://user:secret@host.example:9/v1")
    assert fallback.host == "host.example:9" and "secret" not in repr(fallback)


def test_an_exception_without_a_request_does_not_break_the_host_lookup() -> None:
    # httpx raises RuntimeError from ``.request`` when the exception was built without one.
    assert failure_host(httpx.ConnectError("boom")) == ""


# ── why a request never reached the provider ─────────────────────────────────


def _chain(inner: BaseException) -> httpx.ConnectError:
    request = httpx.Request("POST", "http://127.0.0.1:9/v1/messages")
    outer = httpx.ConnectError("All connection attempts failed", request=request)
    outer.__cause__ = inner
    return outer


@pytest.mark.parametrize(
    ("inner", "reason"),
    [
        (ConnectionRefusedError(errno.ECONNREFUSED, "refused"), "connection refused"),
        (socket.gaierror(socket.EAI_NONAME, "unknown"), "host not found"),
        (ssl.SSLError("handshake"), "TLS handshake failed"),
        (OSError(errno.ENETUNREACH, "unreachable"), "network unreachable"),
        (ConnectionResetError(errno.ECONNRESET, "reset"), "connection reset"),
        (BrokenPipeError(errno.EPIPE, "pipe"), "connection reset"),
        (httpx.RemoteProtocolError("closed"), "connection closed"),
        (RuntimeError("something else"), ""),
    ],
)
def test_the_reason_is_chosen_from_the_exception_types_of_the_chain(
    inner: BaseException, reason: str
) -> None:
    assert network_reason(_chain(inner)) == reason


def test_the_reason_is_found_inside_an_exception_group() -> None:
    group = ExceptionGroup("tried every address", [ConnectionRefusedError(111, "refused")])
    outer = OSError("All connection attempts failed")
    outer.__cause__ = group
    assert network_reason(_chain(outer)) == "connection refused"


def test_the_reason_never_comes_from_message_text() -> None:
    assert network_reason(httpx.ConnectError("connection refused by 10.0.0.1")) == ""


def test_a_refused_connection_is_a_network_failure_with_its_host_and_reason() -> None:
    error = _chain(ConnectionRefusedError(errno.ECONNREFUSED, "refused"))
    failure = request_failure(error, "anthropic")
    assert failure.kind is FailureKind.NETWORK
    assert (failure.host, failure.network, failure.status_code) == (
        "127.0.0.1:9",
        "connection refused",
        None,
    )
    assert classify_turn_failure(error, "anthropic") is FailureKind.NETWORK


def test_a_server_error_is_overloaded_with_its_status_and_no_network_reason() -> None:
    request = httpx.Request("POST", "http://127.0.0.1:18765/v1/messages")
    response = httpx.Response(500, request=request, json={"error": {"type": "api_error"}})
    error = anthropic.APIStatusError(
        "Error code: 500", response=response, body={"error": {"type": "api_error"}}
    )
    failure = request_failure(error, "anthropic")
    assert (failure.kind, failure.status_code, failure.network) == (
        FailureKind.OVERLOADED,
        500,
        "",
    )
    assert failure.host == "127.0.0.1:18765"


# ── the probe: what lauren-ai's step loop does not tell us ───────────────────


class _Failing:
    """A transport whose request fails, or whose stream breaks after one chunk."""

    def __init__(self, error: BaseException, *, after_chunk: bool) -> None:
        self.error = error
        self.after_chunk = after_chunk
        self.model = "m"

    async def complete(self, messages: object, **kwargs: object) -> object:
        if not self.after_chunk:
            raise self.error
        return self._stream()

    async def _stream(self):  # type: ignore[no-untyped-def]
        yield "chunk"
        raise self.error


async def test_the_probe_remembers_why_a_request_failed_and_changes_nothing() -> None:
    error = _chain(ConnectionRefusedError(errno.ECONNREFUSED, "refused"))
    probe = FailureProbe(_Failing(error, after_chunk=False), provider="anthropic")
    with pytest.raises(httpx.ConnectError) as raised:
        await probe.complete([], stream=True)
    assert raised.value is error
    assert probe.last is not None and probe.last.network == "connection refused"
    # Attributes of the wrapped transport pass through.
    assert probe.model == "m"


async def test_the_probe_sees_a_stream_that_breaks_after_it_began() -> None:
    error = _chain(ssl.SSLError("handshake"))
    probe = FailureProbe(_Failing(error, after_chunk=True), provider="anthropic", base_url="")
    stream = await probe.complete([], stream=True)
    assert await stream.__anext__() == "chunk"  # type: ignore[attr-defined]
    with pytest.raises(httpx.ConnectError):
        await stream.__anext__()  # type: ignore[attr-defined]
    assert probe.last is not None and probe.last.network == "TLS handshake failed"


async def test_the_probe_passes_a_request_that_is_not_streamed_through() -> None:
    class _Ok:
        async def complete(self, messages: object, **kwargs: object) -> str:
            return "whole"

    probe = FailureProbe(_Ok(), provider="anthropic")
    assert await probe.complete([], stream=False) == "whole"
    assert probe.last is None


# ── the provider's own number (LEAD 1.5) ─────────────────────────────────────


def _rate_limited(retry_after: str | None) -> anthropic.RateLimitError:
    headers = {"retry-after": retry_after} if retry_after is not None else {}
    request = httpx.Request("POST", "http://127.0.0.1:18765/v1/messages")
    response = httpx.Response(429, request=request, headers=headers)
    return anthropic.RateLimitError("rate limited", response=response, body=None)


def test_the_retry_after_header_of_the_providers_response_is_read() -> None:
    from lauren_ai._exceptions import TransientTransportError

    sdk = _rate_limited("3")
    assert _retry_after_seconds(sdk) == 3.0
    # lauren-ai's wrapper carries no retry_after of its own: the header is still found.
    wrapped = TransientTransportError("rate limited", status_code=429, cause=sdk)
    assert wrapped.retry_after is None
    assert _retry_after_seconds(wrapped) == 3.0
    assert _retry_after_seconds(_rate_limited(None)) is None
    for unusable in ("soon", "-4", "nan", "inf", ""):
        assert _retry_after_seconds(_rate_limited(unusable)) is None
    # An attribute still wins, as before.
    assert _retry_after_seconds(TransientTransportError("x", retry_after=7.0)) == 7.0


# ── the episode's wall-clock window ──────────────────────────────────────────


def test_the_window_counts_from_the_first_failure_and_not_from_the_start_of_the_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = [1_000.0]
    monkeypatch.setattr("agenthicc.runners.retry.time.monotonic", lambda: now[0])
    window = RetryWindow()
    now[0] += 3_600  # an hour of work before anything failed
    assert window.elapsed() == 0.0 and retry_time_left(600, window) == 600
    window.open()
    now[0] += 100
    window.open()  # a second failure does not restart it
    assert window.elapsed() == 100 and retry_time_left(600, window) == 500
    now[0] += 900
    assert retry_time_left(600, window) == 0.0
    assert retry_time_left(0, window) is None
    window.close()
    assert window.elapsed() == 0.0 and retry_time_left(600, window) == 600


# ── the defaults (decided: 600 s and one retry) ──────────────────────────────


def test_the_defaults_are_a_ten_minute_ceiling_and_one_retry_of_a_rejected_request() -> None:
    execution = ExecutionSettings()
    assert execution.transport_retry_max_total_s == 600.0
    assert execution.irrecoverable_error_max_retries == 1
    loaded = _dict_to_config({}).execution
    assert (loaded.transport_retry_max_total_s, loaded.irrecoverable_error_max_retries) == (
        600.0,
        1,
    )


def test_zero_still_turns_the_ceiling_off_and_the_retry_count_can_be_raised_or_disabled() -> None:
    off = _dict_to_config({"execution": {"transport_retry_max_total_s": 0}}).execution
    assert off.transport_retry_max_total_s == 0.0
    more = _dict_to_config({"execution": {"irrecoverable_error_max_retries": 5}}).execution
    assert more.irrecoverable_error_max_retries == 5
    none = replace(ExecutionSettings(), irrecoverable_error_max_retries=0)
    assert none.irrecoverable_error_max_retries == 0
    with pytest.raises(ValueError, match="irrecoverable_error_max_retries"):
        ExecutionSettings(irrecoverable_error_max_retries=-1)
