# Package scripts

## Purpose and source-grounded scope
The `PACKAGE_COMMANDS` phase improves `package.json` scripts so the application exposes coherent commands for development, quality checks, database management, Docker, and deployment. The existing reference names development and quality groups (lint, typecheck, test, check), database tasks (generate, migrate/deploy, seed, reset, studio), and Docker/deployment commands. `phase_impl.py` expects these command groups to be summarized and locally verifiable; the next `VERIFY_PACKAGE` phase checks executable existence and runs non-destructive commands. Inspect the current package manager, dependencies, and existing scripts before editing, and honor the parent workflow's workspace policy.

## Implementation checklist
- Preserve existing useful scripts and ensure each script invokes a real installed executable or another defined script.
- Provide clear development and quality commands consistent with project tooling, naming, and lockfile/package manager.
- Add database commands only where they map accurately to installed Prisma tooling and existing migrations/seeding; label destructive reset behavior clearly.
- Add Docker and deployment preparation commands only when corresponding configuration exists; avoid implying a command deploys without required tooling or credentials.
- Avoid circular script aliases and platform-specific shell syntax where the project expects cross-platform use.
- Document the command groups and safe usage; record exact commands run, results, and any commands intentionally not executed before transition.

## Transition and evidence
The exact transition tool is `submit_package(summary)`. A successful non-empty submission advances to `VERIFY_PACKAGE`; it does not inspect `package.json` or run any script. Summarize the new script groups and local instructions. Persist evidence containing the changed script names, resolution of each command's executable, results for safe checks (lint, typecheck, tests, production build as feasible), and any commands skipped because they are destructive or require external services.

## Failure, recovery, and enforcement limits
If a script references a missing dependency/configuration, correct the package setup or remove the unsupported command rather than leaving a false entry point. Never run destructive reset/deploy commands merely to claim coverage; explain their effects and safe prerequisites. Fix verifier findings and retry. Prompt criteria are not automatically enforced by `submit_package`: it checks only that a summary is non-empty and advances workflow state, not that scripts exist, are safe, or pass.
