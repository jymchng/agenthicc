"""Reasoning-effort vocabulary: one ordered ladder, ``custom`` strings, precedence.

This is a leaf module.  It imports nothing from ``agents``, ``config``,
``subagents`` or ``cli``, so each of them can import it without a cycle
(PRD-267).  Three layers use it:

* the closed :data:`LADDER`, shared by subagent definitions, the
  ``[subagents] default_effort`` setting and the subagent tool schema;
* :func:`parse_effort` / :func:`provider_effort`, which add the
  ``custom:<string>`` escape hatch used by the top-level ``--effort`` flag,
  ``/effort`` command and ``[execution] effort`` setting;
* :func:`resolve_effort`, the pure ``--effort`` > session > config precedence.

Subagent effort resolution (``subagents/pool.py``) deliberately keeps using the
closed ladder only; ``custom`` values are a top-level feature.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal

__all__ = [
    "CUSTOM_CHARSET",
    "CUSTOM_MAX_LEN",
    "CUSTOM_PREFIX",
    "EFFORTS",
    "LADDER",
    "EffortError",
    "EffortResolution",
    "EffortSource",
    "EffortState",
    "effort_indicator",
    "effort_is_costly",
    "parse_effort",
    "provider_effort",
    "rank",
    "resolve_effort",
]

#: Ordered reasoning-effort vocabulary, least to most deliberate.
LADDER: Final[tuple[str, ...]] = ("none", "minimal", "low", "medium", "high", "xhigh", "max")

#: The name call sites import; an alias of :data:`LADDER`, never a second literal.
EFFORTS: Final[tuple[str, ...]] = LADDER

CUSTOM_PREFIX: Final[str] = "custom"
CUSTOM_MAX_LEN: Final[int] = 64
CUSTOM_CHARSET: Final[re.Pattern[str]] = re.compile(r"[A-Za-z0-9._:-]{1,64}")

#: Where a resolved effort came from; ``none`` means no value anywhere.
EffortSource = Literal["--effort", "session", "config", "none"]

_RANKS: Final[dict[str, int]] = {name: index for index, name in enumerate(LADDER)}


class EffortError(ValueError):
    """A rejected effort value, carrying one bounded line safe to print."""


def rank(value: str) -> int | None:
    """Return a ladder value's position, or ``None`` for a custom or unknown value."""
    return _RANKS.get(value)


def _vocabulary() -> str:
    return ", ".join(LADDER) + f", or {CUSTOM_PREFIX}:<string>"


def _custom_payload(payload: str) -> str:
    """Validate a custom string and return it unchanged.

    The failure messages never contain the raw value: a value that fails the
    charset check could carry control characters, and the length error reports
    only the integer length.
    """
    if not payload:
        raise EffortError(
            f"custom effort needs a value: {CUSTOM_PREFIX}:<string> (1-{CUSTOM_MAX_LEN} characters)"
        )
    if len(payload) > CUSTOM_MAX_LEN:
        raise EffortError(
            f"custom effort must be 1-{CUSTOM_MAX_LEN} characters (got {len(payload)})"
        )
    if CUSTOM_CHARSET.fullmatch(payload) is None:
        raise EffortError(
            "custom effort may contain only letters, digits and the characters . _ : -"
        )
    return payload


def parse_effort(text: str) -> str:
    """Return the canonical stored form of an effort value.

    A ladder value is casefolded.  ``custom:<string>`` (one token) and
    ``custom <string>`` (two tokens) both store ``custom:<string>`` with the
    string verbatim: no casefolding and no trimming.  Only plain spaces around
    the whole text are ignored, so a tab, newline or other control character
    anywhere in a custom string is rejected rather than silently dropped.

    :raises EffortError: with one bounded line when the value is not valid.
    """
    trimmed = text.strip(" ")
    folded = trimmed.casefold()
    if folded in _RANKS:
        return folded
    head, colon, tail = trimmed.partition(":")
    if colon and head.casefold() == CUSTOM_PREFIX:
        return f"{CUSTOM_PREFIX}:{_custom_payload(tail)}"
    head, separator, tail = trimmed.partition(" ")
    if separator and head.casefold() == CUSTOM_PREFIX:
        return f"{CUSTOM_PREFIX}:{_custom_payload(tail.lstrip(' '))}"
    if folded == CUSTOM_PREFIX:
        raise EffortError(f"custom effort needs a value; effort must be one of {_vocabulary()}")
    # Echo the value only when it is itself a safe, bounded token.
    if CUSTOM_CHARSET.fullmatch(trimmed) is not None:
        raise EffortError(f"unknown effort {trimmed!r}; effort must be one of {_vocabulary()}")
    raise EffortError(f"effort must be one of {_vocabulary()}")


#: Indicator text is cut to this many characters, so a custom string cannot crowd a line.
_INDICATOR_MAX: Final[int] = 24
#: From this rung up an effort is costly enough to be shown in the warning tone.
_COSTLY_FROM: Final[str] = "xhigh"


def effort_indicator(stored: str) -> str:
    """What a status surface shows for the stored effort, or ``""`` to show nothing (PRD-278).

    Nothing is shown when no effort is set and when it is the rung ``none``:
    neither is a setting the user needs reminding of.  A ladder value is shown
    as written; a custom value keeps its ``custom:`` marker and is bounded.
    """
    if not stored or stored == "none":
        return ""
    if len(stored) > _INDICATOR_MAX:
        return stored[: _INDICATOR_MAX - 1] + "…"
    return stored


def effort_is_costly(stored: str) -> bool:
    """Whether *stored* is a ladder rung at or above ``xhigh``."""
    position = rank(stored)
    return position is not None and position >= _RANKS[_COSTLY_FROM]


def provider_effort(stored: str) -> str:
    """Return the string sent as ``reasoning_effort`` for a stored value.

    ``custom:ultra`` becomes ``ultra`` (verbatim); a ladder value is unchanged;
    an empty value stays empty, which means no key is sent.
    """
    prefix = f"{CUSTOM_PREFIX}:"
    if stored.startswith(prefix):
        return stored[len(prefix) :]
    return stored


@dataclass(frozen=True)
class EffortResolution:
    """The effort a top-level turn uses and which input supplied it."""

    value: str
    source: EffortSource
    #: The live-session value that a ``--effort`` flag currently overrides, if any.
    overridden: str = ""


def resolve_effort(*, flag: str, session: str, config: str) -> EffortResolution:
    """Resolve ``--effort`` > live session > ``[execution] effort`` > nothing.

    Pure function of its three stored-form inputs; an empty string means the
    input is unset.  When the flag wins over a different session value, that
    value is kept in ``overridden`` so ``/effort`` can say the flag wins.
    """
    if flag:
        overridden = session if session and session != flag else ""
        return EffortResolution(flag, "--effort", overridden)
    if session:
        return EffortResolution(session, "session")
    if config:
        return EffortResolution(config, "config")
    return EffortResolution("", "none")


@dataclass
class EffortState:
    """One session's three effort inputs; :meth:`resolution` is what its turns use.

    ``flag`` is the process's ``--effort`` (empty when not given), ``session``
    the value ``/effort`` set, and ``config`` the ``[execution] effort`` the
    session started with (or last saved).  All are stored forms.
    """

    flag: str = ""
    session: str = ""
    config: str = ""

    def resolution(self) -> EffortResolution:
        return resolve_effort(flag=self.flag, session=self.session, config=self.config)
