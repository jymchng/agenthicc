# Environment configuration

## Purpose and source-grounded scope
The `ENV_CONFIG` phase creates the environment-file convention named by the workflow: `.env.local`, `.env.example`, `.env.prod`, and `.env.netlify`, and updates `.gitignore`. Its `phase_impl.py` contract requires every variable to be documented with purpose, scope, acquisition or generation, format, and local-versus-production use, while ensuring real secrets are not committed. The companion `VERIFY_ENV` phase checks file presence, documentation, ignore behavior, code references, and startup/build. Inspect actual environment reads in application/configuration files before defining names; ask `ask_user` if deployment values or intended scope are unclear. Follow the parent workspace access policy.

## Implementation checklist
- Inventory every environment variable referenced by application code, build tooling, Prisma, Docker, and deployment configuration.
- Provide safe templates for local, example, production, and Netlify use, using placeholders rather than working secrets.
- Document each variable's purpose, scope, how to obtain/generate it, expected format, and which environment consumes it.
- Ensure `.gitignore` excludes local/secret-bearing files while still tracking the intended examples/templates; inspect existing rules before modifying them.
- Align names across code and templates, and avoid putting server-only secrets in client-exposed variables.
- Record exact startup/build checks and outcomes, with any unavailable checks called out, before transition.

## Transition and evidence
The exact transition tool is `submit_env(summary)`. It requires a non-empty summary and advances to `VERIFY_ENV`; it does not create, inspect, or validate environment files. Include all four named files, documentation, and local verification instructions in the handoff. Preserve evidence in the project: variable inventory and references, ignore-rule behavior (including tracked/untracked status), and a build/startup test using documented safe local configuration. Never include secret values in evidence.

## Failure, recovery, and enforcement limits
If a variable name is missing or inconsistent, trace the reference to its owner and correct both configuration and docs. If startup cannot run without a real secret or external service, state that limitation and use a safe placeholder only where supported; do not fabricate success. A verifier rejection should be resolved and retried. Prompt criteria are not automatically enforced by `submit_env`; its checks are limited to a non-empty summary and transition, not secret scanning, file completeness, or runtime validation.
