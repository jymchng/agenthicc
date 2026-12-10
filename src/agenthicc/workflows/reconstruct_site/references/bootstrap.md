# Bootstrap phase

# Bootstrap phase

## Purpose and boundaries

Bootstrap prepares a healthy Next.js foundation in the configured `target_directory`. It follows research-gate approval and precedes `global_shell`; it is deliberately not the stage for reproducing the reference header, footer, or route pages. The dynamic prompt asks for Next.js App Router, TypeScript, Tailwind CSS, shadcn/ui, TanStack Query, linting, and formatting. Resolve the project's actual package-manager conventions and avoid overwriting unrelated workspace files. The stable workflow contract applies throughout: use the parent session's workspace scope and access policy, ask a focused `ask_user` question when missing information would materially change the result, and do not invent a separate unrestricted filesystem or command policy.

## Work checklist

- Inspect the target directory and existing project configuration before scaffolding; preserve useful user work and record the actual commands selected.
- Establish the App Router structure and TypeScript configuration, then verify the compiler accepts the project.
- Configure Tailwind and demonstrate it is active in the app rather than merely present as a dependency.
- Configure shadcn/ui so the project can resolve its primitives and styling conventions.
- Install and wire TanStack Query so the application can provide a QueryClient where needed; do not mistake package installation alone for configuration.
- Ensure lint and formatting commands are defined and runnable; capture failures and resolve them before handoff.
- Start the development server and confirm it reaches a healthy response. Run a production build and address configuration errors.
- Keep implementation modest: the next phase owns the reference-matched global shell, and later phases own reusable patterns and route content.

## Inputs, outputs, and exact transition

The phase receives workflow intent, `ctx.target_directory`, shared session memory, and the workspace/security policy. Its first user-facing task is `Scaffold the Next.js project in <target_directory>.` Subsequent attempts remind the agent to transition. The sole transition is the tool call `confirm_bootstrap_healthy(summary)`. Supply a concise but substantive, nonempty summary listing the configured stack and concrete verification outcomes (including compiler, Tailwind, shadcn/ui, Query, lint/format, dev server, and production build). Empty text returns `{ok: false}` with a fix instruction and does not advance. A successful call records the summary in `ctx.artifacts["bootstrap"]`, records `confirm_bootstrap_healthy` as `last_transition`, and returns the workflow to `global_shell`. Prose cannot move the state machine.

## Profile coverage and evidence

The phase-plan entry assigns 25 turns and artifact kind `bootstrap`. Bootstrap belongs to static, application, and production profiles; custom profiles include it only if selected in canonical order. The phase runs in Yolo mode, with a 25-turn limit per `run_phase` invocation and a maximum of five attempts. Workflow evidence includes a phase receipt and summary artifact, while the in-memory summary is also stored on context. These records attest to a submitted handoff, not independent execution of every command; distinguish reported checks from checks actually run and retain logs or command output in the project evidence where appropriate.

## Success, errors, retry, and recovery

Success requires an actual successful transition-tool call after the foundation is healthy. Missing project prerequisites, dependency conflicts, invalid config, build failures, or inaccessible paths should be diagnosed within the configured workspace policy; do not claim readiness around a known failure. Each attempt without a transition is followed by a direct tool-call reminder. The bounded loop retries the same bootstrap phase up to five times, then returns `FAILED` with `bootstrap phase never called confirm_bootstrap_healthy()` if no call succeeds. The declarative retry edge is `bootstrap`. Later validation may request controlled re-entry when this phase is active, which invalidates this phase's and downstream owned evidence so the work can be re-established. When recovering, retain the failure cause, rerun affected checks after the fix, and submit an updated summary. A transition call alone does not run tests or prove the environment is healthy.
