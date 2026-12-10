# Design-system research reference

## Goal and source basis

Extract a consistent, evidence-led visual system from the reference and turn it into practical implementation guidance for the Next.js shell, shared components, and pages. This is the final research phase before the research gate and bootstrap. The workflow describes building shared components over customized shadcn/ui primitives and explicitly frames the design-system work as a token → Tailwind → shadcn → component pipeline (`../phase_impl.py`). The required handoff and transition are defined in `../SKILL.md`.

## Concrete checklist

- Record color roles and observed values for page/surface backgrounds, text, borders, brand accents, links, focus, success, warning, and error states. Distinguish sampled values from visual estimates.
- Identify typography families, weights, sizes, line heights, letter spacing, heading/body hierarchy, and text measure. Note font files only when actually observed.
- Describe spacing rhythm, container widths, grid/gutter behavior, radii, borders, shadows/elevation, and layering conventions.
- Inventory reusable patterns and their variants: buttons, links, cards, forms, selects, dialogs, menus, tabs, tables, badges, navigation, empty/loading/error states, and content modules.
- Capture interaction states—hover, focus-visible, active, disabled, selected, validation, expanded—and note keyboard and touch affordances where observable.
- State responsive adaptations and which rules are shared versus route-specific; coordinate with responsive findings rather than duplicating inconsistent breakpoint assumptions.
- Propose semantic token names and mapping to Tailwind/theme configuration and component primitives. Avoid arbitrary token proliferation; identify exceptions and explain them.
- Assess contrast and legibility risks, flagging values requiring accessibility validation rather than claiming conformance from appearance alone.
- Provide representative references (route, state, viewport, screenshot/artifact ID if available) for each major token or pattern decision.

## Evidence and acceptance

Keep directly observed properties separate from inferred tokens and implementation recommendations. Acceptance requires a compact but usable token vocabulary, component/state guidance, representative evidence, and explicit unknowns. The system should explain how implementation can preserve the reference's visual character while remaining consistent across routes and responsive states. Do not invent exact color codes, font names, or measurements; identify sampling limitations. Later implementation and visual validation must test the proposals against actual renderings.

## Exact handoff and tool

Use the ordinary workspace `write_file` tool to save the complete Markdown handoff at `<target-directory>/research/design_system/design-system.md`. Only then call `submit_design_system(summary)` with a short index of the token and component findings. The transition tool records the summary and advances to bootstrap, but does not create, read, or validate this file. Contracts are in `../SKILL.md` and `../phase_impl.py`.

## Runtime limits and recovery

The phase runner's per-phase work is bounded by `_MAX_ATTEMPTS = 5` in `../phase_impl.py`; avoid indefinite narration or retries. Use configured workspace/browser capabilities only and record gaps honestly. If the transition rejects an empty summary, update the handoff and submit a non-empty index. The research gate can request bounded re-entry to `design_system`; fix the named evidence or consistency issue and resubmit. Re-entry invalidates downstream evidence as determined by the active phase plan, so do not claim downstream approvals remain current. On interrupted runs, use manifest integrity checks, recreate or revalidate missing evidence, and reopen process-scoped browser handles rather than assuming old live sessions survive.
