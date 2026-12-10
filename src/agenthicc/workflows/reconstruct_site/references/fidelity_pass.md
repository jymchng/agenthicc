# Fidelity pass

## Purpose
Do a final side-by-side polish review of the complete application. This phase addresses fine-grained fidelity, not major architectural changes.

## Required prompt evidence and checklist
Compare for 2–4 px spacing differences, incorrect font weights, line heights, border radii, icon sizes, container widths, breakpoints, missing hover/loading states, and inconsistent component variants. Summarize the side-by-side review and any remaining blockers. This checklist is prompt-required; runtime does not compare pixels or inspect the evidence.

## Verdict tools and structured args
- `fidelity_approved(summary: str)`: records approval; summary is stripped but not required to be non-empty or proven.
- `fidelity_rejected(discrepancies: list[dict[str, str]], target_phase: str = "")`: each item is expected to contain `page`, `issue`, `severity`, `suggested_fix`; item fields are not runtime-validated.

Only a successful verdict tool call transitions; prose does not. Invalid non-empty target returns an error without recording. Empty target retries this phase.

## Valid re-entry targets
Standalone valid targets: `init`, `recon`, `visual_research`, `interaction_analysis`, `content_assets`, `responsive_research`, `architecture`, `design_system`, `research_gate`, `bootstrap`, `global_shell`, `component_system`, `page`, `data_layer`, `responsive_pass`. Choose earliest relevant phase (examples: `design_system`, `component_system`, `page`). Plan-driven runs validate against active phase plan and budget.

## Outcome and failure
Approval records fidelity status/completion and advances to `sqlite_db`. Rejection adds discrepancies to visual discrepancy tracking, records status, then re-enters the requested phase or retries here. Exhausting `_MAX_ATTEMPTS` returns `FAILED`, reason `fidelity_pass never reported a verdict`.

## Working checklist
Use a final side-by-side review of the complete application, concentrating on polish left after broad visual validation. Compare corresponding routes and page states at matched viewports. Look for small (roughly 2–4 px) spacing drift, font weight and line-height differences, border radii, icon dimensions, container widths, breakpoint behaviour, missing hover/loading states, and inconsistent variants of shared components. Check repeated components across routes so a local improvement does not create cross-page inconsistency. Prioritize visible, repeated, or interaction-affecting discrepancies; this is not the stage for speculative redesign or major architecture changes. Record the reference/implementation comparison and confirm the correction at the affected viewport when possible.

Call `fidelity_approved(summary: str)` when no blocking discrepancy remains; explain the side-by-side scope and polish checked. The factory trims but does not require the summary or verify that comparison occurred. If defects remain, call `fidelity_rejected(discrepancies: list[dict[str, str]], target_phase: str = "")`. Each discrepancy should contain `page`, `issue`, `severity`, and `suggested_fix`, for example `{"page": "/products", "issue": "Card radius is visibly larger than reference", "severity": "low", "suggested_fix": "Use the shared card radius token"}`. The dictionary field contract is descriptive; runtime does not validate item contents.

Choose the earliest valid re-entry target capable of a durable fix: `design_system` for shared tokens, `component_system` for repeated component details, or `page` for a route-specific issue. An empty target retries this pass. A non-empty target must resolve in the active phase plan and fit the re-entry budget; otherwise the tool returns an error and does not record a rejection. A successful rejection adds discrepancy entries to visual discrepancy tracking, may record a known issue, and returns to the chosen phase; approval records completion and proceeds to `sqlite_db`. Tool calls are the runtime-enforced transition; pixel-level truth and summary quality remain agent asserted. Up to five attempts are permitted. If the phase never receives a successful verdict, the run becomes `FAILED` with `fidelity_pass never reported a verdict`. Keep this review focused on measurable visual polish, preserving accessibility and behaviour validated earlier.
