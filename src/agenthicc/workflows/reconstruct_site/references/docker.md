# Docker packaging

## Purpose and source-grounded scope
The `DOCKER` implementation phase adds the artifacts called out in the `phase_impl.py` contract and existing phase reference: `Dockerfile` (multi-stage where appropriate), `docker-compose.yaml`, `docker-compose-dev.yaml`, `.dockerignore`, and Docker documentation under `docs/`. The intent is reproducible local/runtime packaging consistent with the reconstructed application's real package commands, Prisma setup, database, and environment configuration. A container build or local Compose run is not by itself a production deployment guarantee. Inspect existing project files and use the parent workflow's configured workspace scope/access; ask `ask_user` if consequential deployment details are missing rather than inventing them.

## Implementation checklist
- Create a runtime image using the actual project package manager and build/start commands; use multiple stages where they materially separate build tooling from runtime needs.
- Configure production and development Compose files for appropriate ports, service dependencies, health behavior, and persistent database state.
- Ensure Prisma client generation and database initialization/migration expectations are explicit, and never make normal startup destructively reset user data.
- Exclude dependency trees, local environment files, database files, and irrelevant artifacts from the build context as appropriate.
- Keep real secrets out of image layers and committed files; pass configuration through the documented environment mechanism.
- Add `docs/` instructions for prerequisites, building, running, logs, health checks, stopping, and persistence.
- Persist exact commands, outcomes, and unavailable checks in project evidence before submission.

## Transition and evidence
The exact transition tool is `submit_docker(summary)`. A successful non-empty call advances to `VERIFY_DOCKER`; it stores a short handoff and does not create, inspect, or validate artifacts. Summarize the files and run/verification instructions. Record evidence in project files: Compose syntax validation, image build where available, startup and health/log observations, environment handling, Prisma initialization, database/volume persistence, and documentation paths. State clearly which checks were not feasible.

## Failure, recovery, and enforcement limits
If Docker is unavailable, state that explicitly and run only safe configuration checks available in the environment; never claim an image or service ran without evidence. Diagnose and correct build, startup, port, health, and persistence failures, then rerun the relevant checks. A verifier rejection requires fixing the listed issues and retrying. Prompt criteria are not automatically enforced by `submit_docker`; the tool checks for a non-empty summary and advances state, but does not validate configuration, runtime behavior, or documentation.
