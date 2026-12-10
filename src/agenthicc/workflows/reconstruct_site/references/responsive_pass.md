# Responsive pass phase

## Purpose and scope

Verify and refine the implementation at mobile, tablet, desktop, and large-desktop breakpoints. This is implementation QA after route work (and after `data_layer` when that phase is in the active profile), distinct from the earlier responsive research that observed the reference. Do not merely shrink desktop. Compare how the reference actually changes; inspect navigation, grids, typography, spacing, cards, tables, forms, images, overlays, and menus.

## Transition and acceptance

Call `confirm_responsive(summary)` when handing off the responsive behavior. The tool rejects an empty summary. The summary should state the breakpoint behavior checked and relevant refinements/evidence. A successful transition advances to `visual_validation`; prose is not a transition.

The phase uses Yolo mode, max 30 turns per run, and at most five attempts. If no successful transition call occurs, it fails with `responsive_pass phase never called confirm_responsive()`.

## Profile membership and artifacts

The plan declares artifact kind `responsive` and includes this phase in static, application, and production profiles (custom profiles must select it explicitly in canonical order). The runner stores the submitted summary at `ctx.artifacts["responsive"]` and persists workflow evidence/receipt. No exact artifact file path or automatic viewport test is promised by this phase definition.

## Failure and recovery

The retry edge is this phase. Later visual validation can re-enter earlier phases when allowed by the active plan; the plan invalidates artifacts at and downstream of the selected target. A nonempty summary is the tool's only payload validation, so it must not be mistaken for an automated test verdict. Report the actual viewport/device checks performed; do not imply browser automation ran unless it did.
