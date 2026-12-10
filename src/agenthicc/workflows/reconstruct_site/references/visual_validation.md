# Visual validation

## Purpose
Compare the built site against the reference using screenshot evidence, then approve or route concrete discrepancies to the earliest phase that can fix them.

## Required prompt evidence and checklist
The phase prompt requires comparison for each major route at matching mobile, tablet, and desktop viewports; implementation screenshots captured with `playwright_screenshot` or `cloakbrowser_screenshot`; each returned artifact ID and path passed to `record_reconstruct_screenshot` with role `implementation`; and screenshot/image-comparison tooling where available rather than subjective inspection alone. Compare dimensions, positioning, spacing, alignment, typography, colors, borders, shadows, imagery/assets, and responsive behaviour. Approval summary should report screenshot-comparison evidence per major route.

These are prompt-level expectations, not runtime-enforced checks. Verdict tools do not verify screenshot artifacts, route coverage, viewports, comparison method, or evidence content.

## Verdict tools and structured args
- `visual_approved(summary: str)`: records approval. Summary is stripped but is not checked for emptiness or evidence.
- `visual_rejected(discrepancies: list[dict[str, str]], target_phase: str = "")`: each entry is expected to contain `page`, `issue`, `severity`, `suggested_fix`. This shape is documented, not field-validated at runtime.

Only a successful verdict call transitions; prose alone never advances. An invalid non-empty target returns `{ok: false, error, fix}` without recording a verdict. Empty target retries this phase.

## Valid re-entry targets
Standalone `_REENTRY_STATES` targets: `init`, `recon`, `visual_research`, `interaction_analysis`, `content_assets`, `responsive_research`, `architecture`, `design_system`, `research_gate`, `bootstrap`, `global_shell`, `component_system`, `page`, `data_layer`, `responsive_pass`. Choose the earliest phase able to fix the issue. Plan-driven runs resolve against the active plan and budget; that plan is authoritative.

## Outcome and failure
Approval records visual status and completion, then advances to `interaction_validation`. Rejection records discrepancies/status; a target records a known issue and re-enters it, no target retries here. Exhausting `_MAX_ATTEMPTS` without a successful verdict returns `FAILED`, reason `visual_validation never reported a verdict`.

## Working checklist
1. Enumerate the actual routes in scope; do not treat one representative landing page as coverage of every major route. For each, use the same reference/implementation viewport dimensions and state.
2. Capture screenshots at mobile, tablet, and desktop sizes. Use Playwright or CloakBrowser screenshot tools and link implementation evidence with `record_reconstruct_screenshot`, including its browser artifact ID and path, `role="implementation"`, route, URL, viewport name, width, and height. Include relevant load-state metadata when available.
3. Compare equivalent page states. Inspect page geometry first (container width, section placement, alignment and dimensions), then spacing, typography, color, borders/shadows, imagery/cropping, and responsive transitions. Record concrete deviations rather than “looks off”.
4. Use image comparison tooling where available. If unavailable, state that explicitly and describe the paired captures and visual inspection method. Never imply automated pixel comparison occurred if it did not.
5. For each issue record its route/page, visible symptom, severity, and a fix that identifies the responsible layer. Recheck the affected route and viewport after a correction; ensure fixes did not regress other breakpoints.

The runtime evidence tool links an already-created browser artifact to workflow evidence and updates screenshot IDs/manifest revision. It does not itself capture a screenshot, compare images, decide whether route/viewports match, or require a minimum evidence set. The approval/rejection tools store the agent's verdict and structured payload; they do not prove the visual assertions. A successful tool call, not narrative claims, is the transition boundary. Empty `target_phase` requests another validation attempt; a valid earlier target re-enters implementation, and an invalid target or exhausted re-entry budget is rejected by the validator without recording a verdict. Each phase allows up to `_MAX_ATTEMPTS` (five) attempts; if none yields a successful verdict, the phase fails with the reason above. Keep evidence concise but reproducible: route, viewport, artifact reference, observed mismatch, and post-fix result.
