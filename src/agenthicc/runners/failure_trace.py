"""Where an unexpected turn failure was raised, and the traceback the diagnostics log keeps.

An unexpected failure used to reach the user as "The turn failed unexpectedly (TypeError)"
plus a hint to run ``/logs``, but nothing wrote the traceback to that log (it holds stray
stderr and warnings only), so the one thing needed to fix the bug was thrown away.

Two pieces fix that:

* :func:`raise_site` and :func:`cause_types` are the **identifiers-only** projection that
  goes into the failure message and the error event: the innermost frame as
  ``package/module.py:LINE in function`` and the type names of the exception chain. They
  carry no exception text, argument, local value, source line or absolute path, so they
  stay inside the existing rule that an error event never retains provider payloads.
* :func:`traceback_block` and :func:`append_block` write the full traceback, redacted of
  credentials, to the session's diagnostics log (``~/.agenthicc/logs/<session>.log``),
  which is a local owner-only file, so ``/logs`` shows what the message promised.

Two more kinds of record share that log, and the same rule: the kernel event log, the
conversation, the journal and every payload carry identifiers only; only this owner-only,
redacted, bounded file may hold a traceback.

* :func:`retry_line` is one identifiers-only line per scheduled retry (provider, attempt,
  delay, exception type, raise site), so a session that retried then failed shows why.
* :func:`record_advisory_failure` records, once per session and site, a failure that the
  caller deliberately swallows (a cleanup, a subscriber, a rollback) at WARNING.
"""

from __future__ import annotations

import logging
import os
import re
import time
import traceback
from pathlib import Path
from typing import Final

logger = logging.getLogger(__name__)

#: Anything outside this set is dropped, so a frame name can never inject markup or newlines.
_UNSAFE: Final = re.compile(r"[^A-Za-z0-9_./<>:\- ]")
_MAX_SITE_CHARS: Final = 160
_MAX_CHAIN: Final = 4
_MAX_BLOCK_CHARS: Final = 12_000
_MAX_LINE_CHARS: Final = 400
#: The (session, site) pairs already recorded; bounded so a long-lived process cannot grow it.
_MAX_RECORDED: Final = 4_096
_recorded: set[tuple[str, str]] = set()
#: Directory names after which a path is package-relative (``lauren_ai/_x.py``).
_ROOTS: Final = frozenset({"site-packages", "dist-packages", "src"})


def _clean(value: str) -> str:
    return _UNSAFE.sub("", value)


def _package_relative(filename: str) -> str:
    """*filename* below its ``site-packages`` or ``src`` root, else its last three parts."""
    parts = Path(filename).parts
    for index in range(len(parts) - 1, -1, -1):
        if parts[index] in _ROOTS and index + 1 < len(parts):
            return "/".join(parts[index + 1 :])
    return "/".join(parts[-3:])


def raise_site(exc: BaseException) -> str:
    """The innermost frame of *exc* as ``package/module.py:LINE in function``, or ``""``."""
    tb = exc.__traceback__
    if tb is None:
        return ""
    while tb.tb_next is not None:
        tb = tb.tb_next
    code = tb.tb_frame.f_code
    site = f"{_package_relative(code.co_filename)}:{tb.tb_lineno} in {code.co_name}"
    return _clean(site)[:_MAX_SITE_CHARS]


def cause_types(exc: BaseException) -> tuple[str, ...]:
    """Type names of the exceptions that led to *exc*, nearest first (at most four)."""
    names: list[str] = []
    current: BaseException | None = exc
    while current is not None and len(names) <= _MAX_CHAIN:
        following = current.__cause__
        if following is None and not current.__suppress_context__:
            following = current.__context__
        current = following
        if current is not None:
            names.append(_clean(type(current).__name__))
    return tuple(names[:_MAX_CHAIN])


def _stamp(at: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(at))


def _redacted_traceback(exc: BaseException) -> str:
    """The traceback of *exc*, redacted of credentials, bounded and newline-terminated."""
    from agenthicc.runners.startup import redact_secrets

    body = redact_secrets("".join(traceback.format_exception(exc)))
    if len(body) > _MAX_BLOCK_CHARS:
        body = body[:_MAX_BLOCK_CHARS] + "\n... traceback truncated\n"
    return body if body.endswith("\n") else body + "\n"


def traceback_block(exc: BaseException, *, turn_id: str, at: float) -> str:
    """The text appended to the diagnostics log for one unexpected failure, redacted."""
    header = f"--- turn failed unexpectedly {_stamp(at)} turn={_clean(turn_id) or 'unknown'} ---\n"
    return header + _redacted_traceback(exc)


def retry_line(
    *,
    scope: str,
    provider: str,
    attempt: int,
    max_retries: int,
    delay_s: float,
    error_type: str,
    raised_at: str = "",
    at: float,
) -> str:
    """One diagnostics-log line for a scheduled retry: identifiers and numbers only.

    The exception's text is never an input, so nothing a provider sent can reach the line.
    """
    where = f" at {_clean(raised_at)[:_MAX_SITE_CHARS]}" if raised_at else ""
    line = (
        f"{_stamp(at)} retry scope={_clean(scope)[:32] or 'unknown'}"
        f" provider={_clean(provider)[:64] or 'unknown'}"
        f" attempt={max(0, attempt)}/{max(0, max_retries)} delay={max(0.0, delay_s):.1f}s"
        f" error={_clean(error_type)[:96] or 'unknown'}{where}"
    )
    return line[:_MAX_LINE_CHARS] + "\n"


def append_block(path: Path, block: str) -> None:
    """Append *block* to *path*, creating it owner-only. Blocking: call it in a thread."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
        handle.write(block)


def record_advisory_failure(site: str, exc: BaseException, *, session_id: str = "") -> bool:
    """Record a failure the caller swallows on purpose, once per session and *site*.

    The warning line is identifiers only (the site, the exception type and where it was
    raised); the redacted traceback goes to the session's diagnostics log when *session_id*
    is known. A repeat of the same site in the same session records nothing, so a failing
    subscriber called per token cannot flood the log. Never raises. Returns whether
    anything was recorded.
    """
    key = (session_id, site)
    if key in _recorded:
        return False
    if len(_recorded) >= _MAX_RECORDED:
        _recorded.clear()
    _recorded.add(key)
    where = raise_site(exc)
    logger.warning(
        "agenthicc: %s failed and was skipped (%s%s)",
        _clean(site),
        _clean(type(exc).__name__),
        f" at {where}" if where else "",
    )
    if not session_id:
        return True
    try:
        from agenthicc.tui.diagnostics import diagnostics_log_path

        header = f"--- {_clean(site)} failed and was skipped {_stamp(time.time())} ---\n"
        append_block(diagnostics_log_path(session_id), header + _redacted_traceback(exc))
    except OSError:
        logger.debug("could not write the advisory failure traceback", exc_info=True)
    return True
