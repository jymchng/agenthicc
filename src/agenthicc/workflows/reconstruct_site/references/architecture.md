# Architecture research reference

## Goal and source basis

Translate observed routes, interactions, and content into an implementation architecture that fits the requested scope and constraints. The reconstruct-site workflow orders architecture after responsive research and before design-system extraction. `../SKILL.md` describes the broader target as a Next.js application and instructs implementers to respect the active profile and research gate. The precise handoff contract is `research/architecture/architecture.md` plus `submit_architecture(summary)`, implemented in `../phase_impl.py`.

## Concrete checklist

- Summarize the product intent, target directory, constraints, route inventory, authentication need, static-versus-application nature, and real-versus-mocked API decision from init; flag any unresolved decision rather than assuming.
- Map each route to page responsibility, shared shell, reusable regions, data needs, states, and navigation relationships. Keep route-specific exceptions explicit.
- Propose a component and layout boundary: global shell, shared primitives, page templates, feature components, and ownership of responsive behavior.
- Describe observed data entities, relationships, filtering/sorting/pagination, mutations, loading/empty/error states, and persistence needs. Distinguish observed behavior from proposed implementation.
- Select server/client boundaries and data-fetching strategy consistent with the product and constraints. Identify where browser-only interaction is required and where server rendering is sufficient.
- Document API integration or mock strategy, auth/session assumptions, environment configuration, accessibility requirements, and security-sensitive boundaries without inventing credentials or endpoints.
- Explain dependency order and high-risk decisions, including migration or infrastructure concerns only when the selected profile includes them.
- Keep architecture coherent with the route, interaction, asset, and responsive evidence; record unresolved questions and their impact.

## Evidence and acceptance

Reference routes, state observations, interaction findings, and research artifacts should support consequential decisions. Mark each statement as observed, inferred, or proposed. Acceptance requires a clear route-to-component/data map, explicit boundaries, a viable implementation order, and named uncertainties; architecture must neither contradict evidence nor silently expand scope. Static profile should not be burdened with application or production infrastructure assumptions; application and production scopes must follow their active phase plans.

## Exact handoff and tool

Write the complete handoff using workspace `write_file` at `<target-directory>/research/architecture/architecture.md`, then invoke `submit_architecture(summary)` with a concise decision index. The tool records the summary and advances to design-system research; it does not read or validate the Markdown file. See `../SKILL.md` for the required path and `../phase_impl.py` for runtime behavior.

## Runtime limits and recovery

The runner uses a bounded per-phase attempt limit of five (`_MAX_ATTEMPTS` in `../phase_impl.py`). Ask focused clarifying questions through the established `ask_user` tool if missing information materially changes architecture. Respect the parent workspace scope and access policy; do not broaden permissions to make a plan convenient. If a submission is empty or rejected, refine the file and retry. A research-gate rejection may request targeted re-entry to `architecture`; address specific findings, preserve unaffected evidence, update the handoff, and resubmit within `max_reentries`. Resumed work uses the manifest's recorded profile and phase-plan version; do not reinterpret a resumed run based on changed configuration. Validate referenced artifacts and reopen process-scoped browser capabilities as needed.
