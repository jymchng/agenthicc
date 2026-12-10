# Interaction analysis phase reference

## Goal
Specify how the reference behaves, rather than reproducing only its static appearance. This phase translates observed user-facing behavior into explicit triggers, outcomes, state changes, data dependencies, and visual feedback. Its inventory informs page implementation, shared components, and the later interaction validation pass.

## Concrete checklist
- [ ] Walk the key user journeys and shared navigation paths identified during reconnaissance.
- [ ] Inspect hover, focus, active, selected, disabled, loading, success, and error states where relevant.
- [ ] Exercise dropdowns, navigation transitions, modals/drawers, accordions, tabs, carousels, forms and validation, search/filter, pagination, and infinite scrolling when present.
- [ ] Record keyboard behavior, focus movement, escape/dismissal, and responsive menu behavior.
- [ ] Observe URL paths, query parameters, browser history, and persisted versus transient state changes.
- [ ] Record API/data dependencies and loading/error/empty behavior only when observed; label inferred or untestable behavior.
- [ ] For each behavior specify: interaction, trigger, expected behavior, visual state, data dependency, and URL/state change. Include route, evidence/source, confidence, and implementation consequence.

## Handoff and transition
Use the parent session's authorized workspace and normal `write_file` tool to write substantive findings to `<target_directory>/research/interaction/interaction-analysis.md`. Structure the document as a flow/interaction matrix and include tested steps and evidence, not merely a prose list of features. Add supporting files under the same phase directory if needed. The exact transition tool is `submit_interaction_inventory(summary)`. Its argument is a short index of the persisted findings; the runtime rejects an empty summary and otherwise advances to content/assets. It does not create, read, or verify the Markdown handoff, so write the file first.

## Evidence and acceptance
Every major interaction claim must be tied to a route and observed trigger/outcome; include screenshot/artifact or source references when available. State uncertainty clearly, especially for backend behavior, authentication-only flows, or unavailable states. A good inventory is testable: another person can replay the trigger and know what result, visual feedback, and state change to expect. Browser/tool limitations must remain explicit rather than becoming fabricated behavior. Successful transition-tool invocation, not conversational “done,” marks phase completion.

## Runtime limits and recovery
The runtime gives this phase up to 30 turns per attempt in Yolo mode, with no more than five attempts. If tool execution fails, capture the failure and continue only within configured workspace and browser policy. If a flow cannot be reached, record the blocking condition, affected route/state, and remaining uncertainty, then submit an accurate handoff. On retries, revise the persisted Markdown and include newly acquired evidence; a transition summary alone cannot repair missing files. During resume, reopen process-scoped browser handles and verify stored artifact integrity. Controlled re-entry is bounded by the active workflow's `max_reentries`; when upstream behavior changes, redo affected interactions and validation rather than relying on stale evidence.
