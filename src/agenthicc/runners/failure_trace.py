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
* :func:`traceback_block` and :func:`append_traceback` write the full traceback, redacted of
  credentials, to the session's diagnostics log (``~/.agenthicc/logs/<session>.log``),
  which is a local owner-only file, so ``/logs`` shows what the message promised.
"""

from __future__ import annotations

import os
import re
import time
import traceback
from pathlib import Path
from typing import Final

#: Anything outside this set is dropped, so a frame name can never inject markup or newlines.
_UNSAFE: Final = re.compile(r"[^A-Za-z0-9_./<>:\- ]")
_MAX_SITE_CHARS: Final = 160
_MAX_CHAIN: Final = 4
_MAX_BLOCK_CHARS: Final = 12_000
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


def traceback_block(exc: BaseException, *, turn_id: str, at: float) -> str:
    """The text appended to the diagnostics log for one unexpected failure, redacted."""
    from agenthicc.runners.startup import redact_secrets

    stamp = time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(at))
    header = f"--- turn failed unexpectedly {stamp} turn={_clean(turn_id) or 'unknown'} ---\n"
    body = redact_secrets("".join(traceback.format_exception(exc)))
    if len(body) > _MAX_BLOCK_CHARS:
        body = body[:_MAX_BLOCK_CHARS] + "\n... traceback truncated\n"
    return header + body + ("" if body.endswith("\n") else "\n")


def append_traceback(path: Path, block: str) -> None:
    """Append *block* to *path*, creating it owner-only. Blocking: call it in a thread."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
        handle.write(block)
