# Bash automation

## Purpose and source-grounded scope
The `SCRIPTS` implementation phase adds purposeful, robust Bash automation under `scripts/` for the environment, database, development, quality, Docker, deployment, and diagnostic workflows, together with `docs/scripts.md`. This reflects the phase contract in the existing reference; commands must correspond to the real project setup rather than assume tools or services that are absent. Scripts are operational entry points and should protect user data, avoid leaking secrets, and fail clearly. Inspect current scripts and package commands first, and follow the parent workflow's configured workspace access. Ask `ask_user` if a consequential behavior such as database deletion or deployment target is not specified.

## Implementation checklist
- Add only scripts that provide a clear reusable task; use safe shell practices such as strict error handling, quoted expansions, and explicit prerequisites.
- Make environment setup idempotent and avoid printing secret values; provide templates/placeholders, not credentials.
- Distinguish safe database initialization/seeding from destructive reset, and require deliberate confirmation or tightly scoped disposable local targets for destructive actions.
- Ensure development, quality, Docker, deployment, and diagnostics scripts call existing tools/configuration and propagate failures accurately.
- Provide clear usage/help and meaningful exit statuses; avoid hard-coded user-specific paths and unsafe broad cleanup.
- Add `docs/scripts.md` describing purpose, prerequisites, invocation, side effects, and recovery; persist test evidence before transition.

## Transition and evidence
The exact transition tool is `submit_scripts(summary)`. A successful non-empty call advances to `VERIFY_SCRIPTS`; it stores a handoff and does not create, inspect, or run scripts. Summarize script groups and safe run instructions. Record script paths, syntax/lint checks, non-destructive command results, prerequisite behavior, and any dangerous commands intentionally left unexecuted. Note unavailable host tools or services honestly.

## Failure, recovery, and enforcement limits
If a script fails, preserve the command/output, fix the root cause, and rerun safe checks. Do not execute a destructive script against an existing user database or production target merely for verification. A paired verifier rejection should be addressed and retried. Prompt criteria are not automatically enforced by `submit_scripts`; the tool checks for a non-empty summary and advances state but does not inspect script safety, documentation, or successful operation.
