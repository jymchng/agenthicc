# Prisma ORM and migrations

## Purpose and source-grounded scope
This document describes the `PRISMA` implementation phase in the production-infrastructure extension of `reconstruct_site`. The phase contract in `phase_impl.py` asks for a Prisma schema/client layer over the SQLite database, migrations, seed and reset behavior, relations, generated types, and local instructions. Treat this as the ORM/data-model implementation step; the next `VERIFY_PRISMA` phase separately checks behavior. The configured scope is Prisma over SQLite, and neither this combination nor a successful workflow transition is a claim of production database suitability. Inspect the project's existing package manager, application data access, and schema before changing files. Respect the parent workspace policy and ask `ask_user` rather than guessing at consequential requirements.

## Implementation checklist
- Add a Prisma schema that accurately models the app's records and relations, with explicit identifiers and appropriate constraints.
- Configure the datasource and environment-variable reference consistently with the existing SQLite setup; do not embed secrets.
- Add reproducible migration and client-generation workflow, plus deterministic seed and reset/reseed behavior.
- Use generated types and keep database access in the appropriate server-side application boundary.
- Document fresh-database setup and existing-database migration commands, their expected effects, and local verification.
- Persist full implementation details and evidence in project files before handing off.

## Transition and evidence
The exact transition tool is `submit_prisma(summary)`. A successful non-empty submission advances to `VERIFY_PRISMA`, but it records only a short handoff and does not create, inspect, or validate artifacts. Include schema, generated client, migration approach, seed/reset, relations, types, and local instructions in the handoff. Preserve evidence in the repository: changed-file paths, exact commands and results for schema validation/client generation, migration from a clean database, and seed/reset behavior. Distinguish checks actually run from those unavailable.

## Failure, recovery, and enforcement limits
If generation or migration fails, retain the useful diagnostic, correct schema/configuration, and retry safely; do not report an unrun migration as successful. A verifier rejection lists issues to repair before retry. Avoid destructive reset commands against user data unless clearly scoped to a disposable local database. Prompt criteria are not automatically enforced by `submit_prisma`: the tool checks for a non-empty summary and signals the state transition, not schema quality, migration correctness, or evidence completeness.
