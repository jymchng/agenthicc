# Project documentation

## Purpose and source-grounded scope
The `DOCS` implementation phase produces comprehensive project documentation under `docs/`. The source contract in `phase_impl.py` and the existing phase reference call for an overview/getting started guide; architecture, source/components, and data model; Prisma and TanStack Query; environment configuration; development/testing; Docker, Caddy, Netlify and deployment; Bash automation; package commands; troubleshooting, security and operations; and reconstruction decisions. Documentation must describe the actual artifacts and commands in the project, not aspirational infrastructure. Inspect the completed implementation and current repository before writing. Respect the parent workflow's workspace scope and access policy; ask `ask_user` when necessary facts cannot be established safely.

## Implementation checklist
- Organize a usable `docs/` entry point and link the guides so readers can find setup, data, operations, and deployment topics.
- Explain actual architecture, routes/components, data model, Prisma lifecycle, and TanStack Query/server boundary.
- Document all environment variables and safe local setup without including secrets.
- Provide tested development, quality, package, database, Docker, Caddy, and deployment commands with prerequisites and side effects.
- Include troubleshooting and security/operations caveats, especially destructive database actions and SQLite persistence limitations in deployment contexts.
- Record reconstruction decisions and unresolved limitations explicitly; verify links and paths against the repository.
- Persist validation evidence, exact commands, outcomes, and unavailable checks before transition.

## Transition and evidence
The exact transition tool is `submit_docs(summary)`. A successful non-empty submission advances to `VERIFY_DOCS`, but does not create, render, or audit documentation. Summarize the guides completed and validation performed. Keep evidence in project files or the handoff: guide paths, checked commands against `package.json`/scripts, link/path review, and any documentation build or markdown checks actually run. Clearly identify checks not available.

## Failure, recovery, and enforcement limits
If docs reveal implementation gaps, do not paper over them with inaccurate instructions; either fix the implementation in scope or document the verified limitation. If a link, path, or command is stale, correct it and recheck. The verifier may reject specific issues; resolve and retry. Prompt criteria are not automatically enforced by `submit_docs`: it requires a non-empty summary and advances state but does not validate accuracy, completeness, links, or command behavior.
