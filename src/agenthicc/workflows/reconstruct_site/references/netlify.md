# Netlify deployment configuration

## Purpose and source-grounded scope
The `NETLIFY` phase configures Netlify through `netlify.toml`. The implementation contract in `phase_impl.py` specifically calls for build and publish settings, redirects, headers, functions where needed, and a documented SQLite production limitation. This is deployment configuration for the reconstructed app; it must reflect the actual framework output and package scripts rather than copied assumptions. SQLite persistence on typical ephemeral/serverless deployment filesystems must not be presented as durable production storage. Inspect the app's build behavior and existing configuration, preserve project conventions, and ask `ask_user` if deployment choices cannot be established from source. Use only the parent's configured workspace scope/access.

## Implementation checklist
- Set the real build command and publish/output directory based on the project's framework and package scripts.
- Include Prisma client generation in the appropriate build path when required by the app; do not make generation depend on undeclared local state.
- Add redirects/rewrites, security or caching headers, and functions only when supported and needed by the app; avoid speculative rules that mask routing errors.
- Identify required environment variables by name and scope without adding secret values; align them with the environment documentation.
- Document Netlify build/deploy expectations and explicitly explain SQLite's production persistence limitation and any required alternative/constraint.
- Persist configuration rationale, exact commands, outcomes, and checks unavailable in project files before transition.

## Transition and evidence
The exact transition tool is `submit_netlify(summary)`. A successful non-empty submission advances to `VERIFY_NETLIFY`; it does not inspect `netlify.toml`, run a build, or create evidence. Summarize the configuration and local verification instructions. Preserve evidence showing the actual build command and output directory, Prisma generation behavior, production build result, relevant routing/header/function decisions, and where the SQLite limitation is documented. Distinguish local checks from a real Netlify deployment, which may be unavailable.

## Failure, recovery, and enforcement limits
If deploy-specific services or credentials are unavailable, do not claim a deployment occurred; validate the build and config locally where possible and report the gap. If the framework's runtime model is incompatible with configured SQLite persistence, state the limitation honestly rather than imply durable writes. Repair verifier findings and retry. Prompt criteria are not automatically enforced by `submit_netlify`; it accepts a non-empty summary and advances state, but does not validate deployment compatibility, configuration, or the database caveat.
