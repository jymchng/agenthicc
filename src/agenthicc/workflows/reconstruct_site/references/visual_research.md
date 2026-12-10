# Visual research phase reference

## Goal
Create a measured visual specification grounded in reference captures and direct observation. The work documents visual hierarchy, typography, spacing, geometry, color, surface treatment, assets, and responsive composition for major routes. Treat screenshots and measurements as evidence, not inspiration; vague labels such as “modern” or “clean” do not provide implementable guidance.

## Concrete checklist
- [ ] Use the route inventory to cover every major route and representative layout family.
- [ ] Capture reference screenshots at mobile, tablet, and desktop sizes where browser access permits; record actual viewport dimensions and page state.
- [ ] After each `playwright_screenshot` or `cloakbrowser_screenshot`, pass the returned artifact ID and path to `record_reconstruct_screenshot` with role `reference`, route, viewport, dimensions, and state.
- [ ] Measure/estimate with clear confidence: content max-width, columns/grid, section spacing, card padding/radius, typography sizes/weights/line heights, colors, borders, shadows, and control dimensions.
- [ ] Describe navigation, buttons, forms, tables, cards, overlays, image crops, iconography, and relevant hover/focus/active/loading visuals when observed.
- [ ] Compare layouts across viewports; note what reflows, hides, stacks, scrolls, or changes hierarchy.
- [ ] For every observation, identify route/viewport/state and evidence reference; separate direct observation, estimate, inference, and unknown.

## Handoff and transition
Write the complete Markdown handoff with the ordinary workspace `write_file` tool at `<target_directory>/research/visual/visual-observations.md`. Add supporting Markdown in that research directory if needed. Reference screenshot artifacts by their returned IDs and paths; do not invent screenshot evidence. Then call `submit_visual_spec(summary)`, a phase-control tool that accepts a non-empty short index of the measured findings. It records the summary and moves to interaction analysis but does not write or validate the handoff. The project file is mandatory before the transition call.

## Evidence and acceptance
Acceptance requires route/viewpoint coverage appropriate to scope, concrete visual properties that an implementer can act on, and traceability from each key claim to a screenshot or observed source. Make gaps explicit where a browser capability or reference state is unavailable. The durable evidence store links screenshot artifacts and phase observations into the run manifest; on resume, integrity is verified. A missing capture is a visible limitation, not permission to substitute a guessed rendering.

## Runtime limits and recovery
Visual research runs in Yolo mode, max 30 turns per attempt, and has at most five attempts in the runner. Only a successful `submit_visual_spec` advances state. If capture or recording fails, preserve the actual error, retry within the authorized browser configuration, and document remaining gaps; do not expand workspace or network policy. A resumed phase must reopen browser handles. If the run is rejected or re-entered, refresh the required downstream visual evidence and do not cite stale captures as current.
