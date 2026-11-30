---
title: "SUBAGENT-21: A role's own timeout applies when a spawn call gives none"
status: Superseded by SUBAGENT-31
version: 1.0.0
date: 2026-11-30
priority: P2
related_prds:
  - SUBAGENT-12
  - SUBAGENT-18
  - SUBAGENT-20
  - SUBAGENT-31
---

# SUBAGENT-21 — A role's own timeout applies when a spawn call gives none

Implements proposal E1 of [SUBAGENT-20](SUBAGENT-20-capability-gaps-and-enhancements.md),
tracked as [issue #54](https://github.com/jymchng/agenthicc/issues/54), which
the owner labelled `should-implement`.

## Problem

A role declares its own wall-clock limit in `SubagentTypeSpec.max_turn_time_s`
(the built-in implementer 180 s, executor 300 s, tester 180 s, documenter and
verifier 150 s; every other role the one-hour default). The model-facing
`spawn_subagents` tool declares `timeout_s: float = DEFAULT_SUBAGENT_TIMEOUT_S`,
so every call carries a value (3600 s) even when the model passed none. That
value is handed to the pool, then to each worker, and `SubagentWorker._run`
prefers it to the role's: the implementer's 180 s never applies to a worker
spawned through the tool. The role limit is only reachable by a direct
`SubagentWorker` caller. Two numbers describe one limit and the wrong one wins.

## Current behavior and diagnosis

Baseline is `8517ab0` (`origin/main`).

1. [`spawn_subagents`](../../src/agenthicc/subagents/tool.py) declares the
   default and validates it with `_validate_timeout_s`; the result is passed as
   `SubagentPool(timeout_s=...)`.
2. [`SubagentPool`](../../src/agenthicc/subagents/pool.py) stores it and hands
   it to `SubagentWorker` on the first attempt and on every retry (it is `None`
   only for a direct pool caller).
3. `SubagentWorker._run` computes `self._timeout_s if self._timeout_s is not
   None else self._spec.max_turn_time_s`. The fallback to the role already
   exists. Only the tool's default prevents it from ever being reached.
4. The pool seeds `WorkerState.timeout_s` with the same expression, so the
   panel's stuck-worker diagnostics follow the effective value; the
   `pool_opened` event reports one pool-wide `timeout_s` (`self._timeout_s or
   DEFAULT_SUBAGENT_TIMEOUT_S`), which is wrong as soon as roles differ.

## Scope

In scope: the `timeout_s` default of `spawn_subagents`, the value the pool
reports on `pool_opened`, and the documents that state the old default.

Out of scope: changing any role's own value; making a limit larger than a
role's own impossible (an explicit `timeout_s` still sets the limit for every
worker in the call, in either direction); the unrelated waits
(`collect_subagent_results(wait=true)`, `ask_parent`, the provider request
timeout, the parent turn watchdog).

## Proposed design

1. `spawn_subagents(timeout_s: float | None = None, ...)`. Omitted (or `null`),
   each worker runs under its own role's `max_turn_time_s`. A value validates as
   before (finite, greater than zero, not a bool) and applies to every worker of
   that call, overriding the roles.
2. `DEFAULT_SUBAGENT_TIMEOUT_S` stays what it is: the `max_turn_time_s` of a
   role that declares none (custom roles, explorer, planner, reviewer,
   researcher). The tool no longer imports it. "The tool default applies only to
   roles without one" holds because the role default is the same constant.
3. The pool states each worker's limit instead of one pool-wide number. The
   `pool_opened` event drops its pool-level `timeout_s` and each entry of its
   `workers` list carries that worker's `timeout_s`. A pool built with an
   explicit value reports it for every worker; otherwise each worker reports its
   role's. The `or DEFAULT_SUBAGENT_TIMEOUT_S` expression is deleted.
4. The tool docstring (the provider-facing description of the argument) says the
   value is optional and defaults per role.

Replaced, not layered: no second argument, no alias, no fallback branch. The
worker's existing "explicit value, else the role's" expression becomes the only
path; the tool simply stops supplying a value of its own.

## Failure behavior

- A role limit elapsing fails that worker with `stop_reason="timeout"` and the
  error `timed out after <role seconds>s` (the message already reports the
  effective value), and sibling workers continue.
- An invalid `timeout_s` is refused with `timeout_s must be a finite number
  greater than zero`, unchanged. `null` is not invalid: it means "use the roles".
- Risk named by the issue: a worker that relied on the hour-long default by
  accident now stops at its role's limit (180 s for an implementer). The parent
  reads `timed out after 180s` and can pass a larger `timeout_s`.

## Acceptance criteria and verification

| ID | Acceptance criterion | Required automated evidence |
| --- | --- | --- |
| A1 | A spawn that gives no `timeout_s` forwards none to the pool, so each worker's limit is its role's. | Unit: the tool's schema has no default for `timeout_s` and the pool receives `timeout_s=None`. |
| A2 | An explicit `timeout_s` still applies to every worker of the call, larger or smaller than the role's. | Unit: the existing forwarding test, and a `pool_opened` event listing the explicit value per worker. |
| A3 | A real worker spawned through the tool without `timeout_s` stops at its role's limit, with the named reason. | Unit: an implementer-like role with a tiny `max_turn_time_s` and a blocked `_execute` fails with `stop_reason="timeout"` and `timed out after` in the error when spawned through the tool without `timeout_s`. |
| A4 | `WorkerState.timeout_s` and `pool_opened` report each role's own limit. | Unit: a pool of an implementer and an explorer reports 180 and 3600 on the two workers. |
| A5 | Invalid values are still refused; `null` is accepted. | Unit: the existing invalid-value parameterisation, plus `timeout_s=None`. |

## Automated evidence

| Criterion | Test coverage |
| --- | --- |
| A1, A5 | [Tool schema and forwarding](../../tests/unit/test_subagent_pool.py) |
| A2 | [Explicit override](../../tests/unit/test_subagent_pool.py) |
| A3 | [A role's limit through the tool](../../tests/unit/test_subagent_pool.py) |
| A4 | [Per-worker limits on the pool's state and event](../../tests/unit/test_subagent_pool.py) |

## Documentation

`docs/guides/subagents.md`, `skills/subagents/SKILL.md`, `llms.txt` and
`llms-full.txt` stated "defaults to one hour" for the tool; they now state the
per-role rule. `CHANGELOG.md` is left for the owner's single changelog change.

## Implementation sequence

1. Change the tool default and docstring, delete the tool's use of the
   constant.
2. Report per-worker limits on `pool_opened`; delete the pool-wide field.
3. Tests, then the documents above.

## Relation to the removal of the time cap

Superseded by [SUBAGENT-31](SUBAGENT-31-no-subagent-time-cap.md). The owner
decided that subagents have no time cap at all and no per-role cap, so
`max_turn_time_s`, the tool's `timeout_s` and the per-worker `timeout_s` on
`pool_opened` that this PRD added no longer exist. This document stays as the
record of what was briefly true on `main`.
