---
title: "SUBAGENT-30: Run a worker on another provider profile"
status: In verification
version: 1.0.0
date: 2026-11-30
priority: P3
issue: "#66 (SUBAGENT-20 proposal E13)"
related_prds:
  - SUBAGENT-20
  - SUBAGENT-28
  - SUBAGENT-29
  - prd-162
  - prd-197
  - prd-266
---

# SUBAGENT-30 — Run a worker on another provider profile

## The decision

SUBAGENT-20 left E13 as a question: "Decide whether a role or call may name
another configured provider profile." The owner labelled it should-implement, so
the answer is **yes, a task may, under four constraints**:

1. **The operator opts in per profile.** `[subagents] provider_profiles = [...]`
   lists saved `[providers.NAME]` profiles. Empty, the default, changes nothing
   and hides the field. The model sees profile *names*; it never supplies a
   provider, endpoint, header or key.
2. **A task chooses, a role does not.** The choice stays visible in the call.
3. **The Safe/Plan/Yolo ceiling applies.** Sending a task and its context to a
   provider is outbound network use.
4. **No credential ever leaves the process boundary of the profile's own
   transport**: not into a prompt, tool result, event, approval, transcript or
   fingerprint.

## Problem

`tool.py` refuses a model from another provider ("model provider … does not
match session provider") and every worker reuses `parent_runner._transport`.
Cheap search on one provider while the session runs on another is impossible,
even though saved profiles and `/model` already switch providers for the
session. The risk SUBAGENT-20 named: this "widens the credential and policy
surface: usage accounting, effort vocabularies and failure handling all become
per-provider". Each is answered below.

## Design

### Router (`subagents/providers.py`)

`ProviderRouter(config, allowed, conversation_id)` is the one place that turns a
profile name into something a worker can run on.

- `route(profile)` returns a `ProviderRoute(profile, provider, model, execution)`
  or a `ProviderRefusal(code, message)`:
  `provider_not_allowed` (not in `provider_profiles`), `provider_unknown` (listed
  but not saved), `provider_unusable` (`capabilities.tools = false`, or the profile
  does not resolve), `provider_credentials_missing` (names the environment
  variable via the existing `credential_variable`, never a value). Resolution
  reuses `runners.model_switch.execution_for`, the path `/model PROFILE` uses.
  The route holds the resolved `ExecutionSettings` (credentials) with
  `repr=False`; it is read only through `provider_options()` and the router's
  transport.
- `transport(route)` builds the profile's transport once with `build_llm_config`
  and lauren-ai's `_build_transport`, the two calls `_LazyAgentRunner` makes.

Config load rejects a `provider_profiles` entry that is not a saved profile.

### Admission (`spawn_subagents`)

`SubagentTask.provider` is the profile name. The tool resolves each named profile
while parsing, so a refusal names `tasks[i].provider` and its code before any
worker exists. A routed task's `model` is checked against the *profile's*
provider and `subagents.allowed_models`; the call-wide `model` (a session-provider
model) does not apply to it, the call-wide effort (a shared ladder) does.

### The ceiling

After the resume cache (a cached result sends nothing) and before the pool,
`_provider_ceiling` reads the spawn policy snapshot: the `network` capability
blocked (Plan) refuses with `provider_blocked_by_mode`; requiring approval (Safe)
asks once for all profiles in the call through the session's approval broker, and
a denial or an absent broker refuses with `provider_not_approved`; Yolo and a
session with no mode policy at all proceed. The approval request carries the
profile names only.

### The worker

A routed `SubagentWorker`:

- takes its **transport** from the router;
- runs on the task's model, else the **profile's model**, never the role's,
  `subagents.default_model` or the parent's, which are session-provider values;
- takes its **request options** (temperature, top-p, headers, body fields) from
  the profile, not the session's: the session's can carry another provider's
  headers;
- resolves **effort** as the task's, else the profile's own `reasoning_effort`;
  the role's and operator's effort are session-provider values. The existing
  one-shot retry without an effort the provider rejects still applies;
- records **usage** under the profile's provider and model;
- fails with `provider_unavailable` (exception type only) if its transport cannot
  start, and with the router's code if it was built without a usable route;
- gets **no nested pool**, because a nested pool is built on the session's
  transport. Workers on the session provider keep nesting, and their pools may
  route to the same listed profiles.

`SubagentStarted` reports `provider` (the profile name), `model` and `effort`.
The resume fingerprint hashes each task's profile and the profile's provider and
model, never a credential.

### Where the router lives

It is built once per agent turn from the turn's configuration and
`provider_profiles`, and cached in the router for the turn; a profile's transport
is therefore built at most once per turn that routes. Transports are not closed
explicitly, as the main provider's is not. A session-lifetime router and
explicit close are left out (below).

## Left out, deliberately

- **Role-level provider** (`provider:` in an agent definition): widens who can
  choose; revisit with evidence of need.
- **Provider-specific effort vocabularies**: the shared ladder is sent as
  `reasoning_effort`; an unsupported value falls back to none, as today.
- **Per-profile budgets, fallbacks between providers, and routing a nested
  pool's worker transport**: out of scope.
- **Session-lifetime router and closing transports**: a follow-up.
- **A repository-layer guard**: `provider_profiles` and `[providers.*]` come from
  the same layered configuration as `[execution] base_url`; a project file that
  can already redirect the whole session can redirect a worker. No new trust rule
  is added here.

## Acceptance criteria

| ID | Criterion | Evidence |
| --- | --- | --- |
| C1 | Empty `provider_profiles` leaves the schema without `provider`, and a supplied one is refused `provider_not_allowed`. | `tests/unit/test_subagent_provider_routing.py` |
| C2 | Unlisted, unknown, unusable and credential-less profiles are refused with their code; the missing one names the variable and no value. | same |
| C3 | Plan blocks, Safe asks once with profile names only and honours deny and no-channel, Yolo proceeds; a call with no provider task never asks. | same |
| C4 | No credential appears in the tool result, tasks, fingerprint, approval request, route repr or events. | same |
| C5 | A routed worker uses the profile's provider, model, options and transport, not the session's; its effort rules differ as designed. | same |
| C6 | A routed task's model is checked against the profile's provider and the allow-list. | same |
| C7 | A routed worker has no nested pool. | same |
| C8 | A transport that cannot start fails the worker `provider_unavailable` with no exception text. | same |
| C9 | `SubagentStarted` reports provider, model and effort; the profile is part of the fingerprint. | same |
| C10 | Config load accepts saved profiles only and redacts nothing it should not. | same |

## Implementation sequence

1. `subagents/providers.py`, `provider_profiles` in `SubagentSettings` and config.
2. Worker, pool and nested-pool wiring; model, effort and option resolution.
3. Tool: schema, per-task resolution, ceiling, fingerprint, `agent_turn` router.
4. Tests, guide, configuration reference, architecture note, `llms-full.txt`.
