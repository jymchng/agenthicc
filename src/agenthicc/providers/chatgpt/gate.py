"""The PRD-268 Phase 0 gate (section 7, FR-1): passed.

``agenthicc provider login chatgpt`` must not start a sign-in against OpenAI until a
maintainer with an eligible ChatGPT plan has run ``scripts/chatgpt_plan_probe.py``,
recorded the results in PRD-268 section 17.5, and the tool-declaration question (Q1) has
a workable answer. The owner ran the probe on 2026-11-30: plain top-level function tools
work (Q1), a tool-result turn round-trips with no reasoning replay (Q2), and the results
are recorded in section 17.5, so :data:`PHASE_0_GATE_PASSED` is true.

The constant stays as the single switch a maintainer can close again if OpenAI withdraws the
route (the command then refuses and says why, and contacts nothing); nothing else reads it.

It gates ``provider login chatgpt``, with or without ``--device-code``.
"""

from __future__ import annotations

from typing import Final

__all__ = [
    "GATE_REFUSAL",
    "PHASE_0_GATE_PASSED",
]

PHASE_0_GATE_PASSED: Final = True

GATE_REFUSAL: Final = (
    "ChatGPT plan sign-in is switched off in this build. PRD-268 section 17.5 records the "
    "live Phase 0 probe that enabled it; a maintainer closed the gate again, usually because "
    "OpenAI changed or withdrew plan usage. Nothing was contacted and nothing was stored."
)
