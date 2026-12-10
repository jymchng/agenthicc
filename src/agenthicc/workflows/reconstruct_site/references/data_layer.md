# Data layer phase

## Scope and static-profile caveat

This phase implements a TanStack Query data layer where the reference uses dynamic data. The prompt calls for query functions and keys, mutations, cache behavior, loading and error handling, invalidation, and pagination/infinite queries as applicable. Separate data access from presentation (UI → TanStack Query → API abstraction → backend/API). If the real backend is unavailable, create a clean mock/data abstraction rather than embedding API behavior in components.

**This phase is absent from the static profile.** Its plan membership is application and production only. Static runs skip it; do not describe the static workflow as implementing a TanStack Query data layer or treat static omission as an error. It is included in custom profiles only when selected in canonical order.

## Transition and acceptance

Call `confirm_data_layer(summary)` after implementation. Empty summary is rejected. The handoff should state which data behavior and separation/mock strategy were implemented. A successful call advances to `responsive_pass`; prose alone does not.

Yolo mode, up to 30 turns per run, and at most five attempts are configured. If no successful transition call arrives, the runner fails with `data_layer phase never called confirm_data_layer()`.

## Artifacts and recovery

The plan declares artifact kind `data_layer`; the runner stores the submitted summary in `ctx.artifacts["data_layer"]` and persists phase evidence/receipt. It does not prescribe a project file path or independently validate query behavior. The default retry target is this phase. Later interaction/performance/fidelity validations can target earlier phases subject to active-plan validation; evidence owned by the target and downstream is invalidated on re-entry.

## Limits

The transition tool validates only that a summary is nonempty and signals the handoff. It does not prove a backend exists, that queries are correct, or that loading/error/cache cases were tested. Record actual verification evidence separately and avoid claiming unsupported guarantees.
