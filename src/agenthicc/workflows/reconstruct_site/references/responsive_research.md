# Responsive research reference

## Goal and source basis

Document how the reference adapts across widths, heights, and input modes, separating directly observed behavior from breakpoint hypotheses. This is a required discovery handoff before architecture and implementation; the workflow's `SKILL.md` specifies a default mobile/tablet/desktop matrix of 390×844, 768×1024, and 1440×900, configurable through workflow viewports. The runtime transition is `submit_responsive_research(summary)` in `../phase_impl.py`. The workflow prompts require full Markdown notes written first with the ordinary `write_file` tool.

## Concrete checklist

- Inspect every in-scope route at each configured viewport, including top, middle, and bottom regions when the page scrolls.
- Record actual viewport dimensions, orientation, touch capability, browser state, and route. Cite screenshots or browser artifacts only when actually captured.
- Measure or estimate content width, margins, grid columns, gutters, navigation changes, image crop, typography wrapping, and vertical spacing. Label estimates as estimates.
- Observe reflow and state changes: desktop navigation collapse, drawers, reordered regions, hidden/revealed content, table overflow or transformation, sticky elements, dialogs, and touch-target behavior.
- Check long labels, dense content, narrow widths, and dynamic states for clipping, overlap, horizontal scrolling, inaccessible controls, and excessive blank space.
- Identify breakpoint intervals from observed transitions by narrowing the width where feasible; do not report a conventional CSS breakpoint as observed unless tested.
- Capture uncertainty and unavailable viewport cells, including tool/browser limitations, rather than filling gaps with assumptions.
- Convert findings to implementation rules and a route-by-viewport coverage matrix, highlighting exceptional pages and shared patterns.

## Evidence and acceptance

A complete handoff covers every route and viewport in the active configuration or explicitly names unavailable cells and rationale. Each key rule is tied to an observation, measurement, or artifact; facts, hypotheses, and unknowns remain distinct. Acceptance means the next implementer can derive responsive behavior without guessing, knows which patterns are global versus route-specific, and has testable risks and expected layouts. The research gate may accept a degraded baseline only through its explicit approval path and named exceptions; notes alone do not constitute approval.

## Exact handoff and tool

Use workspace `write_file` to create `<target-directory>/research/responsive/responsive-observations.md` before invoking `submit_responsive_research(summary)`. The tool stores a short handoff summary and advances to architecture; it does not create or validate the file. The required path and tool are specified in `../SKILL.md` and the implementation is in `../phase_impl.py`.

## Runtime limits and recovery

Phase turns are bounded by the runner's five-attempt ceiling (`_MAX_ATTEMPTS` in `../phase_impl.py`); do not wait indefinitely for a missing tool call. Use only the parent's authorized workspace and browser configuration. When a viewport cannot be reached, record the limitation and retain the evidence gap. A rejected/empty transition summary should be corrected and resubmitted. Research-gate rejection can send the workflow back to `responsive_research`; address named gaps, capture evidence where possible, update the handoff, and resubmit within the configured bounded re-entry budget. On resume reopen browser handles, which are process-scoped, and verify artifact integrity before relying on old captures.
