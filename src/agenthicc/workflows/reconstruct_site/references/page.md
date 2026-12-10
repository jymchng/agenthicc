# Page phase

## Purpose and route-by-route behavior

`page` is a dynamic phase, re-entered once per route in `pages_to_implement`; it is not one aggregate page-generation pass. The route list is derived from route inventory, and `page_index` is the durable cursor. Each entry identifies the current exact route and current position/total. The prompt requires re-inspecting the corresponding reference page and implementing its layout, content, responsive behavior, interactions, data fetching, loading states, and error states, then comparing visually and fixing discrepancies. A page is explicitly not complete merely because it renders.

For every route, call `complete_page(page_route, summary)` with that route and a nonempty summary. The tool rejects missing route or summary. On successful signal, the runner marks `implementation_status[route] = "implemented"`, increments `page_index`, and returns to PAGE for the next route. The route argument is recorded; the code does not validate it against the current route before incrementing, so callers should use the exact route named in the current prompt. After all routes, PAGE advances to `data_layer`. If there are no routes, it records a no-routes completion and proceeds without a per-route tool call.

## Prompt, limits, and acceptance

The first turn names route, ordinal, total, and reference URL. Retries ask for `complete_page` for the current route. Yolo mode, max 40 turns per `run_phase`, and up to five attempts apply per route. A missing transition after those attempts sets a route-specific failure reason and returns `FAILED`. Acceptance here is the required nonempty handoff call; the tool does not independently test rendering, fidelity, or functionality.

## Profile membership and artifacts

The plan marks PAGE dynamic, assigns 40 max turns and the `page` artifact kind, and includes it in static, application, and production profiles. Custom profiles must explicitly include it in canonical order. Route progress is exposed separately from the static phase count. The phase does not attach a per-route artifact in its handler; phase evidence is persisted by the plan-driven runner, while per-route summaries/status and cursor live in context/checkpoint state.

## Failure and recovery

The declared retry edge is `page`. Later validation can re-enter PAGE when allowed by the active plan. On resume, the durable `page_index` is intended to pick up the exact route; do not assume a transition call constitutes verified implementation. The workflow bounds retries and fails if a route never receives a successful transition call.
