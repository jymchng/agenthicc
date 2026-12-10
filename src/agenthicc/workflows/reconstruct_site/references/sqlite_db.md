# SQLite local database

## Purpose and source-grounded scope
This is the production-implementation phase `SQLITE_DB`, not the following `VERIFY_SQLITE` review. The phase contract in `phase_impl.py` calls for a local SQLite database with schema initialization, deterministic seed data, reset/reseed workflow, application consumption, and no records hard-coded in UI components. SQLite is the local-development persistence layer for the reconstructed application; do not imply it is a production deployment database. Inspect the existing project structure and conventions first, and preserve the parent workflow's configured workspace scope and access policy. Ask `ask_user` if database requirements or consequential choices remain ambiguous; do not invent secrets or broaden access.

## Implementation checklist
- Define a coherent schema for the modeled records and relationships; initialize it repeatably from a clean workspace.
- Add deterministic, representative seed data and a documented reset/reseed command or procedure that can safely be repeated.
- Route application data access through the database-backed layer. Components should consume application data, not embed records as constants.
- Keep local database files and generated/runtime state out of version control where appropriate; do not add real credentials.
- Persist implementation notes, exact commands, outcomes, and any unavailable checks in project files before transition.

## Transition and evidence
The exact transition tool is `submit_sqlite(summary)`. It accepts a non-empty summary and advances to `VERIFY_SQLITE`; it does not create files, inspect artifacts, or prove correctness. Include schema/init, seed, reset/reseed, application consumption, and local verification instructions in the summary, with evidence recorded in the project itself. Useful evidence includes changed-file paths, command output, a fresh initialization, repeatable seed/reset results, and a code search or inspection showing components do not own database records.

## Failure, recovery, and enforcement limits
If initialization, persistence, or a command fails, record the exact failure and repair it before submission. The paired verifier can reject with concrete issues; fix those issues and retry rather than claiming success. Do not silently substitute in-memory or hard-coded records for the requested persistence layer. The runner has finite turns and attempts, so report unavailable prerequisites plainly. Prompt criteria are instructions to the agent and are not automatically enforced by `submit_sqlite`; only its non-empty-summary check and workflow transition are enforced.
