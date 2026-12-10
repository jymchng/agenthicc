# TanStack Query data layer

## Purpose and source-grounded scope
This is the `TANSTACK_QUERY` production-implementation phase for the reconstructed application. According to the phase contract in `phase_impl.py`, it introduces the QueryClient/provider wiring, query and mutation functions, query keys, cache invalidation, and user-visible loading/error/empty/mutation states. Prisma must remain server-only: browser-facing code must not import or bundle Prisma. This phase implements the client data-access experience; `VERIFY_TANSTACK` is the subsequent review phase. Examine existing routes, data abstractions, and framework conventions before editing, and use only the parent workflow's configured workspace scope/access.

## Implementation checklist
- Install or use the existing compatible TanStack Query dependency and configure a QueryClient with appropriate lifecycle boundaries for the application.
- Mount the provider in the correct client boundary without turning unrelated server-rendered UI into client code.
- Define stable query keys and typed query/mutation functions that call an application boundary rather than directly accessing Prisma.
- Invalidate or update relevant cached queries after mutations; handle loading, error, empty, and pending/success/failure states.
- Keep server-only database code on the server and avoid leaking credentials or database implementation details to clients.
- Document the data flow and commands/checks, and persist the implementation and evidence before transition.

## Transition and evidence
The exact transition tool is `submit_tanstack(summary)`. A successful non-empty call advances to `VERIFY_TANSTACK`; it does not write evidence or validate code. Summarize provider/query/mutation/key/invalidation behavior and the Prisma boundary. Store evidence in project files, including relevant paths, commands/results, and concrete coverage of UI states and cache behavior. If a browser bundle or framework build output was inspected to establish server-only separation, record the method and result.

## Failure, recovery, and enforcement limits
If provider setup creates hydration or server/client boundary errors, fix the boundary rather than suppressing the error or moving Prisma into client code. For a failed mutation, preserve an actionable error state and ensure cache recovery/invalidation is coherent. The verifier may reject with issues; address them and retry. Prompt criteria are not automatically enforced by `submit_tanstack`: the tool validates only that the summary is non-empty and advances workflow state, not the implementation, tests, or evidence.
