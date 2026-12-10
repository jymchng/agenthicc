# Performance

## Purpose
Inspect implementation choices and runtime characteristics that affect loading, rendering, and stability.

## Required prompt evidence and checklist
Inspect unnecessary client components and JavaScript; image optimisation; caching; query behaviour; rendering performance; bundle size; and layout shifts. Apply Next.js features appropriately. Record concrete inspection evidence (measurements or commands where available) in the summary. These are prompt requirements; the verdict tools do not run benchmarks, measure bundles, or enforce budgets.

## Verdict tools and structured args
- `perf_approved(summary: str)`: records approval; stripped but not checked for non-empty content or evidence.
- `perf_rejected(issues: list[dict[str, str]], target_phase: str = "")`: expected issue keys are `area`, `issue`, `severity`, `suggested_fix`; not structurally validated beyond the tool argument types.

Successful tool call is required to transition; prose is insufficient. Invalid non-empty target does not record the verdict; empty target retries this phase.

## Valid re-entry targets
Standalone valid targets: `init`, `recon`, `visual_research`, `interaction_analysis`, `content_assets`, `responsive_research`, `architecture`, `design_system`, `research_gate`, `bootstrap`, `global_shell`, `component_system`, `page`, `data_layer`, `responsive_pass`. Prefer earliest relevant target; prompt examples include `page`, `data_layer`, `component_system`. Plan-driven target resolution uses active plan/budget.

## Outcome and failure
Approval records status/completion and advances to `fidelity_pass`. Rejection records status and either re-enters requested phase (adding a known issue) or retries here. Exhausting `_MAX_ATTEMPTS` returns `FAILED`, reason `performance phase never reported a verdict`.

## Working checklist
Review the built application and its framework patterns, separating measurable findings from code-review hypotheses. Identify unnecessary client components and JavaScript; check whether server rendering or static output can be used appropriately. Inspect image sizing, formats, lazy loading and layout reservation; check caching and query behaviour, including repeated or avoidable requests. Review rendering work, bundle composition/size, and layout shifts. Run available build or bundle-analysis commands and capture representative measurements, viewport, command/tool and conditions. When no measurement tooling is available, state the limitation and label observations as qualitative rather than presenting estimates as metrics. Recommend changes with a direct relation to observed cost and avoid optimizations that damage correctness or fidelity.

To approve use `perf_approved(summary: str)` and include the inspected areas and any measured evidence. The factory trims and stores the summary but does not require it to be non-empty, run benchmarks, measure bundles, or enforce budgets. Use `perf_rejected(issues: list[dict[str, str]], target_phase: str = "")` for problems; each item should include `area`, `issue`, `severity`, and `suggested_fix`, e.g. `{"area": "images", "issue": "Hero image shifts layout while loading", "severity": "medium", "suggested_fix": "Set intrinsic dimensions or an aspect ratio"}`. Runtime does not validate item fields or confirm the diagnosis.

Re-enter the earliest phase responsible for the fix: `page` for page-level payload/rendering, `data_layer` for query/request behaviour, or `component_system` for shared component code. The empty target requests another performance attempt. A non-empty target is accepted only if the active phase plan resolves it and re-entry budget remains; invalid requests return an error and do not set a verdict. Successful approval moves to `fidelity_pass`; successful rejection either records a known issue and returns to the requested phase or repeats performance. No prose-only claim transitions state. The loop allows five attempts; failure to produce a successful verdict ends in `FAILED` with `performance phase never reported a verdict`. The agent must distinguish runtime-observed state transition from agent-asserted performance quality and provide reproducible evidence for any material claim.
