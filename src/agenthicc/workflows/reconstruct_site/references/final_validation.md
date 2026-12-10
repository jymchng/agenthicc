# Final validation

## Purpose
Run the final implementation gate and end the workflow as complete only when validation passes; record a concrete blocker otherwise.

## Required prompt evidence and checklist
Run type checking, linting, tests where available, a production build, route validation, visual validation, and interaction validation. Confirm all required routes work; no console errors; no broken images/missing assets; responsive layouts work; TanStack Query functions correctly; shadcn/ui components are used appropriately; Tailwind styling is consistent; and Next.js conventions are followed. Never report success if critical validation failed.

These are prompt requirements. The runtime does not run these commands or independently verify routes, errors, assets, responsiveness, libraries, or evidence. The approval tool only enforces a non-empty summary.

## Verdict tools and structured args
- `final_approved(summary: str)`: non-empty after trimming is runtime-enforced; empty returns `{ok: false, error, fix}` and does not transition. The summary content and claimed checks are not otherwise validated.
- `final_blocked(issue: str)`: a concrete non-empty issue is required; empty returns `{ok: false, error, fix}` and does not transition.

These tools have no re-entry argument. Only a successful tool call changes workflow status; prose cannot complete or block it.

## Outcome and failure
`final_approved` records final status/completion and returns `COMPLETE`. `final_blocked` records the issue, marks the phase blocked, and returns `BLOCKED` (not a retry). Exhausting `_MAX_ATTEMPTS` without a verdict returns `FAILED`, reason `final_validation never reported a verdict`.

## Working checklist
Treat this as the closing evidence gate, not a recap of intended work. Run type checking, linting, available tests, and a production build; include exact commands and pass/fail results, or clearly mark an unavailable gate as unverified. Validate each required route directly. Check browser console errors, broken images and missing assets, responsive behaviour, TanStack Query operation, appropriate shadcn/ui use, consistent Tailwind styling, and Next.js conventions. Revisit visual and interaction validation evidence rather than assuming earlier approvals prove the current tree: rework can invalidate prior checks. Record the version/revision or otherwise identify what was validated, plus any skipped checks and why. Never claim completion when a critical check failed; distinguish non-blocking caveats from material blockers.

The success tool is `final_approved(summary: str)`. Its argument must be non-empty after trimming; otherwise it returns `{ok: false, error, fix}` and does not transition. The tool does not parse the summary, run commands, check routes, or verify its assertions. The blocked tool is `final_blocked(issue: str)`. It similarly requires a non-empty concrete issue and returns an error without transition if blank. Neither tool accepts a re-entry target. Use an actionable blocker that identifies the failed gate or reproducible issue rather than a vague “not ready”.

Runtime-enforced facts are limited: a successful tool call controls the transition, the final summary or issue cannot be blank, and the runner records `COMPLETE` on approval or `BLOCKED` on blocker. Typecheck/lint/tests/build execution, route and browser inspection, framework appropriateness, and the truth/completeness of evidence are agent responsibilities, not runtime checks. Prose cannot complete or block the workflow. The phase retries up to five times if no valid verdict is made; exhausting attempts returns `FAILED` with `final_validation never reported a verdict`, distinct from a deliberate `BLOCKED` result. A blocked run is an explicit terminal outcome and is not automatically retried. Make the final summary auditable by listing each gate, result, and any remaining unverified area.
