"""The PRD-268 Phase 0 gate (section 7, FR-1): passed.

``agenthicc provider login chatgpt`` must not start a sign-in against OpenAI until a
maintainer with an eligible ChatGPT plan has run ``scripts/chatgpt_plan_probe.py``,
recorded the results in PRD-268 section 17.5, and the tool-declaration question (Q1) has
a workable answer. The owner ran the probe on 2026-11-30: plain top-level function tools
work (Q1), a tool-result turn round-trips with no reasoning replay (Q2), and the results
are recorded in section 17.5, so :data:`PHASE_0_GATE_PASSED` is true.

The constant stays as the single switch a maintainer can close again if OpenAI withdraws the
route (the command then refuses and says why, and contacts nothing); nothing else reads it.
"""

from __future__ import annotations

from typing import Final

__all__ = [
    "DEVICE_CODE_INFERENCE_REFUSAL",
    "DEVICE_CODE_INFERENCE_WIRED",
    "DEVICE_CODE_PROBE_COMMAND",
    "GATE_REFUSAL",
    "PHASE_0_GATE_PASSED",
]

PHASE_0_GATE_PASSED: Final = True

GATE_REFUSAL: Final = (
    "ChatGPT plan sign-in is switched off in this build. PRD-268 section 17.5 records the "
    "live Phase 0 probe that enabled it; a maintainer closed the gate again, usually because "
    "OpenAI changed or withdrew plan usage. Nothing was contacted and nothing was stored."
)

#: The device-code sign-in (``provider login chatgpt --device-code``, Codex's public client)
#: stores a credential, but where its token is accepted is not known: ``api.openai.com/v1`` (the
#: route the ``chatgpt`` provider uses) or only ``chatgpt.com/backend-api/codex``. Until the
#: owner has run the probe and PRD-268 section 17 records the answer, no session, model list
#: or catalog sends that token anywhere: this stays false and every reader fails closed. Wiring
#: an inference route is a separate change that flips it.
DEVICE_CODE_INFERENCE_WIRED: Final = False

DEVICE_CODE_PROBE_COMMAND: Final = "uv run python scripts/chatgpt_device_probe.py"

#: One bounded line (an error message is cut at 240 characters, so this must fit whole).
DEVICE_CODE_INFERENCE_REFUSAL: Final = (
    "This device-code sign-in has no inference route yet: it is not known which endpoint "
    f"accepts its token, so it is sent nowhere. From a checkout run `{DEVICE_CODE_PROBE_COMMAND}`."
)
