# Accessibility

## Purpose
Check that the reconstruction is accessible; never sacrifice accessibility merely to reproduce the reference's appearance.

## Required prompt evidence and checklist
Review semantic HTML; keyboard navigation; visible focus states; labels; ARIA only where necessary; contrast; heading hierarchy; button/link semantics; and form and dialog accessibility. Summarize the inspected pages/states and evidence. This is agent-performed prompt work, not an automated accessibility scan enforced by the runtime.

## Verdict tools and structured args
- `a11y_approved(summary: str)`: records approval; summary is stripped but not checked for emptiness or evidence.
- `a11y_rejected(issues: list[dict[str, str]], target_phase: str = "")`: each issue is expected to contain `page`, `issue`, `severity`, `suggested_fix`; runtime does not validate item fields.

Only successful verdict calls transition. Invalid non-empty target returns an error without recording the rejection; empty target retries this phase. Prose alone never advances.

## Valid re-entry targets
Standalone valid targets: `init`, `recon`, `visual_research`, `interaction_analysis`, `content_assets`, `responsive_research`, `architecture`, `design_system`, `research_gate`, `bootstrap`, `global_shell`, `component_system`, `page`, `data_layer`, `responsive_pass`. Choose earliest relevant phase (prompt examples: `global_shell`, `component_system`, `page`). Plan-driven runs use the active plan and budget as authority.

## Outcome and failure
Approval records status/completion and advances to `performance`. Rejection records status; with a target it records a known issue and re-enters, without one it retries accessibility. Exhausting `_MAX_ATTEMPTS` returns `FAILED`, reason `accessibility phase never reported a verdict`.

## Working checklist
Inspect the rendered interface and implementation across representative routes and states, including forms and dialogs; do not assume semantic correctness from visual appearance. Confirm semantic elements match their purpose: headings are hierarchical, links navigate, buttons perform actions, and form controls have programmatic labels and useful validation messages. Check keyboard-only use from entry through all interactive controls, logical focus order, visible focus indication, no keyboard trap, and sensible focus placement/return when dialogs open and close. Inspect accessible names and roles; use ARIA only when native semantics are insufficient. Review text and essential non-text contrast, and test responsive layouts without clipping focus indicators or controls. Note the routes, states, and input method examined.

For approval call `a11y_approved(summary: str)` with the inspected scope and evidence. The summary is stripped but can be empty; the runtime does not run an accessibility scanner or verify claimed keyboard/contrast results. For findings call `a11y_rejected(issues: list[dict[str, str]], target_phase: str = "")`. Each issue should use `page`, `issue`, `severity`, and `suggested_fix`, such as `{"page": "/account", "issue": "Email field has no accessible name", "severity": "high", "suggested_fix": "Associate a visible label with the input"}`. The factory does not enforce these dictionary keys. Do not trade accessibility away to imitate the reference: where the original is inaccessible, preserve an accessible implementation and report the divergence.

Use the earliest phase able to correct the issue. `global_shell` may own shared navigation or global focus patterns, `component_system` shared controls/dialogs, and `page` route-specific markup. `target_phase=""` means retry accessibility. Target validation checks the current plan and re-entry budget; invalid targets fail the tool call without recording a verdict. Runtime observes a successful transition-tool call and stores approval/rejection status; it does not certify the audit itself. With a target, rejection creates a known issue and re-enters that phase; without a target, the phase retries. Up to five attempts are allowed; no successful verdict by then produces `FAILED` and `accessibility phase never reported a verdict`. Report specific reproducible failures and verify fixes rather than approving based on intent or source inspection alone.
