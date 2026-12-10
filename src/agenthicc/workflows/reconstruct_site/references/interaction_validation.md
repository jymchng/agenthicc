# Interaction validation

## Purpose
Exercise the site's major user flows and compare their behaviour with the reference.

## Required prompt evidence and checklist
Test navigation, search, filtering, forms, dropdowns, dialogs, tabs, pagination, authentication, data loading, error handling, and responsive menu. Verify each behaves like the reference and describe tested flows and results in the approval summary. These checks are required by the phase prompt; the runtime does not execute or independently verify flows or evidence.

## Verdict tools and structured args
- `interaction_approved(summary: str)`: records approval; summary is stripped, not checked for emptiness or evidence quality.
- `interaction_rejected(discrepancies: list[dict[str, str]], target_phase: str = "")`: each item is expected to have `flow`, `issue`, `severity`, `suggested_fix`; fields are not runtime-validated.

Only a successful tool call changes phase. Prose is not a verdict. Invalid non-empty target returns an error and does not record; empty target retries this phase.

## Valid re-entry targets
Standalone valid targets: `init`, `recon`, `visual_research`, `interaction_analysis`, `content_assets`, `responsive_research`, `architecture`, `design_system`, `research_gate`, `bootstrap`, `global_shell`, `component_system`, `page`, `data_layer`, `responsive_pass`. Prefer earliest relevant target (commonly `data_layer` or `page`). Plan-driven execution validates against its active phase plan and budget.

## Outcome and failure
Approval records status/completion and advances to `accessibility`. Rejection records discrepancies/status and either re-enters the requested phase or retries here. Exhausting `_MAX_ATTEMPTS` without a verdict returns `FAILED`, reason `interaction_validation never reported a verdict`.

## Working checklist
Treat this as a behaviour review, not a visual pass. Derive the expected flow and outcome from the reference, then exercise the reconstructed site through real controls rather than inferring behaviour from source code. Cover navigation and responsive navigation; search and filtering; form entry, validation, submission and failure; dropdowns; dialogs and dismissal; tabs; pagination; authentication when in scope; data loading and empty/error states. Include keyboard and pointer where input modality changes the outcome. For each flow note the starting route/state, action sequence, expected result from reference, observed result, and whether it passed. Verify that controls produce meaningful state changes and that errors/loading feedback are visible and recoverable.

The approval contract is `interaction_approved(summary: str)`. Supply a concise summary containing flows actually exercised and their results. The runtime strips whitespace and stores the summary but does not require non-empty text or inspect whether tests were run. To report defects call `interaction_rejected(discrepancies: list[dict[str, str]], target_phase: str = "")`. Every discrepancy should contain `flow`, `issue`, `severity`, and `suggested_fix`; for example `{"flow": "search", "issue": "Submitting a query leaves results unchanged", "severity": "high", "suggested_fix": "Connect the submit handler to the query state and render filtered results"}`. These item keys are part of the tool contract documentation and are not checked individually at runtime.

An empty target retries interaction validation. For a known defect choose the earliest valid phase that can resolve its cause: usually `data_layer` for query/state/data behaviour or `page` for control wiring and rendering. The standalone active phase plan also accepts earlier targets such as `global_shell` or `component_system`; target validation is against the active plan, so do not assume every name is valid in every profile. Invalid targets and exhausted re-entry budget return an error without setting the transition event. A successful tool call is required; claims in prose do not advance. On rejection with a target, runtime records a known issue and returns to that phase; without a target it retries this phase. The phase loops up to five attempts (`_MAX_ATTEMPTS`), then returns `FAILED` with `interaction_validation never reported a verdict`. The runtime does not run browser flows, compare against the reference, or validate the truth of an approval; the agent is responsible for gathering and accurately reporting evidence.
