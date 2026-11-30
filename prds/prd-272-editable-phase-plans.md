---
title: "PRD-272: Editable Phase Plans, at Design Time in create_workflow and at Run Time in Generated Workflows"
status: "Reverted (2026-11-30)"
version: 0.2.0
created: 2026-11-29
scope: "whether and how an executing agent may create, read, update and delete phases: (A) the phases of the workflow being designed inside create_workflow, and (B) the planned work units of a generated workflow while it runs, as goal_flow does"
related_prds:
  - PRD-194 # goal_flow dynamic goals and phase-plan control
  - PRD-271 # One module per phase
  - PRD-273 # create_workflow tool surface audit
tags:
  - create_workflow
  - goal_flow
  - workflows
---

> **Reverted on 2026-11-30: the owner reset `src/agenthicc/workflows/create_workflow/` to its state at commit ab27d2d0 (before PRD-271, 272, 273 and 276), so none of the behaviour below is in the tree. Kept as history.**

# PRD-272 — Editable phase plans

## 1. The question

> Perhaps the workflow can also be flexible like `goal_flow` in allowing the
> executing agent to CRUD phases.

"The workflow" can mean two things, and they are different features:

| | A. Design time | B. Run time |
|---|---|---|
| Whose phases | The phases of the new workflow being designed in `create_workflow` | The work units of a generated workflow while it executes |
| Who edits | The authoring agent, during the design phase | The agent running the generated workflow |
| Today | Not possible: the design is one prose string | Possible only by hand-writing what `goal_flow` wrote for itself |

This PRD covers both and recommends doing A now and B as an opt-in building
block afterwards.

## 2. What goal_flow actually does

Worth stating precisely, because "CRUD phases" overstates it.

`goal_flow` has a **fixed** topology of five phases: `clarify`, `decide_goals`,
`implement`, `verify`, `summarize`. What the agent edits is not that topology.
It edits an ordered list of goals, each of which becomes one implement-and-verify
cycle. The tools call a goal a "phase" (`phase_id` is the goal's stable id).

| Tool | Effect |
|---|---|
| `append_goal(goal)`, `insert_goal(index, goal)` | Add a pending work unit |
| `postpone_phase(phase_id, reason)` | Defer it until other eligible units have run |
| `bring_forward_phase(phase_id, reason)` | Move it to the front |
| `skip_phase(phase_id, reason)` | Skip without claiming it was verified |
| `delete_phase(phase_id, reason)` | Logical delete; history is kept |

What makes it safe, all in `workflows/goal_flow/runner.py`:

- Stable ids, never positions.
- Every mutation takes a reason and writes a `GoalMutationReceipt` with a
  revision number.
- Deletion is logical.
- Limits (`max_goals`, text length).
- The list is in the checkpoint, and a mutation of the active unit ends the
  current phase only after the request is durably recorded.
- The plan is dynamic prompt context, so editing it does not invalidate the
  prompt cache.

There is no update of a unit's text, and no new *kind* of phase can be created:
a new unit always runs the same implement and verify code. That restriction is
the reason it is safe: the agent changes what work is queued, never what code
runs.

All of this is private to `goal_flow` (about 2,700 lines). No other workflow can
reuse it, and `create_workflow` neither teaches it nor offers it: its inspection
tools and prompts contain no mention of a runtime plan.

## 3. Part A — a structured phase plan in create_workflow

### 3.1 Today

The design phase ends with `finalize_design(design: str, workflow_name: str)`.
The design is one string, stored as `ctx.design` and pasted into the generation
and validation prompts under `[WORKFLOW DESIGN]`.

Consequences:

- The runtime does not know what phases were designed. It cannot check that the
  generated package has them, or name the files it expects.
- "The file does not match the recorded design" is judged by the validating
  model reading prose.
- Revising one phase means restating the whole design.
- A rejection sends the author back to regenerate with no record of which phase
  was wrong.

### 3.2 Proposal

The design becomes a small durable record the author edits with tools, in the
style of `goal_flow`'s receipts:

| Tool | Effect |
|---|---|
| `add_phase(name, objective, role, mode, max_turns, after)` | Create a phase |
| `update_phase(name, ...)` | Change its fields |
| `remove_phase(name, reason)` | Delete it |
| `set_transition(phase, outcome, target)` | Add or change one edge; one transition tool per outcome |
| `remove_transition(phase, outcome)` | Delete an edge |
| `show_phase_plan()` | Read the current plan and its validation |
| `finalize_design(summary)` | Accept it; refused while the plan is invalid |

Each phase record: name, objective, role, mode, turn limit, its transition
outcomes and targets, whether it has a runner-owned gate, and free-text notes.

`finalize_design` applies to the plan the structural checks the validator
already applies to a generated plugin (`_check_phases`: unique names, valid
roles, turn limits, edges that name existing phases), and adds reachability,
which is new. A broken graph is then refused at design time, not after
generation.

### 3.3 What the plan is then used for

This is why Part A is worth doing, and why it belongs with PRD-271:

1. **It names the files.** One `phases/<name>.py` per record. Generation can be
   driven one phase at a time ("write `phases/research.py` for this record"),
   and the runner knows when every file exists.
2. **Mechanical conformance.** The validator compares the generated plugin's
   `PhaseSpec` list and edges with the plan. "Matches the design" stops being a
   model's reading of prose.
   This compares phases and edges, which the validator already inspects. File
   layout is separate: PRD-271 checks it and only warns.
3. **Targeted repair.** A validation failure is attributed to a phase record, so
   repair rewrites one module.
4. **Editing an existing workflow.** The same tools let an author open a
   published workflow's plan, add or change one phase and regenerate only that
   module. Today any change is a full re-authoring.
5. **Resume.** The plan is in the checkpoint; an interrupted design resumes with
   the phases already agreed.

The prose design is kept as a `notes` field, so nothing the author could say
before is lost.

## 4. Part B — a runtime plan for generated workflows

### 4.1 What to offer

Build a shared, opt-in helper (for example `agenthicc.workflows.phase_plan`)
modelled on `goal_flow`'s mechanism: the record type, the receipt, the mutation
tools, the limits, the checkpoint codec and the dynamic-context rendering.
`create_workflow` teaches it with one inspection tool and offers it as a design
choice: "this phase iterates over a list the agent may edit".

**`goal_flow` itself is not rewritten** (the owner's decision, 2026-11-29). It
keeps its own implementation, unchanged. The helper is new code for generated
workflows; `goal_flow` is its reference, not its first client. The cost of that
choice is stated in section 8: two implementations of one idea.

A generated workflow that opts in gets exactly what `goal_flow` has: an ordered,
editable list of work units that all run the same phase code.

### 4.2 What not to offer

**Creating new phase kinds at run time**, meaning new prompts, new tools or new
code decided by the executing agent. Reasons:

- A phase is code, a tool set and a capability ceiling. Letting a running agent
  define one bypasses `create_workflow`'s validation and the trust model for
  authored extensions.
- The checkpoint topology must be reconstructible from persisted fields
  (`resolve_checkpoint_topology`). An arbitrary runtime graph cannot be resumed
  safely.
- The prompt cache contract assumes stable policy text.

If a workflow needs a genuinely new phase, the route is to edit the workflow
(Part A, use 4), which is validated and published like any authored change.

### 4.3 Reordering fixed phases

A middle case: letting the agent skip or reorder the workflow's own declared
phases (not work units). `resolve_checkpoint_topology` already exists for
runners that "filter, skip, generate, or reorder phases", so the engine permits
it. This PRD does not propose a general tool for it. Skipping a verification
phase by the agent's own decision is the thing gates exist to prevent; a
workflow that wants an optional phase can model it as an explicit transition.

## 5. Recommendation

| Part | Recommendation | Why |
|---|---|---|
| A. Structured plan in `create_workflow` | **Do it**, together with PRD-271 | It is what makes one-module-per-phase checkable, and it enables editing an existing workflow |
| B. Shared runtime plan helper | **Do it after A**, opt-in, as new code. `goal_flow` is left as it is | The mechanism is proven in `goal_flow`; a helper makes it teachable to generated workflows |
| New phase kinds at run time | **Do not** | Section 4.2 |
| Agent-driven skipping of declared phases | **Do not**, for now | Section 4.3 |

## 6. Acceptance criteria

Part A:

1. The design phase can add, update and remove phases and transitions, and read
   the plan back, without restating the whole design.
2. `finalize_design` is refused while the plan has an unknown target, no start
   phase or an unreachable phase, with the specific defect named.
3. The plan survives an interruption and a restart of the design phase.
4. Validation fails with a named phase when the generated plugin's phases or
   edges differ from the plan.
5. Opening a published workflow yields its plan; changing one phase regenerates
   only that phase's module and the plugin declaration.

Part B:

6. `goal_flow`'s source and behaviour are unchanged by this PRD; its existing
   tests pass without modification.
7. A generated workflow can opt in and gets append, insert, postpone, bring
   forward, skip and delete with receipts and limits.
8. No tool lets a running workflow define a prompt, a tool or a capability.

## 7. Decisions for the owner

| Decision | Options | Recommendation |
|---|---|---|
| Which reading did you mean? | A, B, or both | Both, A first |
| Keep prose designs as well? | Plan only; or plan plus free-text notes | Plan plus notes |
| Should Part A allow editing a published workflow in the first version? | Yes; or new workflows only at first | New workflows first; editing second, since it needs the trust and republication path |
| Part B: add an `update` of a unit's text? `goal_flow` has none | Add; or keep parity | Keep parity. Changing queued work's text after others depended on it needs a design of its own |

## 8. Risks

| Risk | Mitigation |
|---|---|
| More design tools means a longer design phase | The plan replaces prose the author writes anyway; `show_phase_plan` is one call |
| The plan and the generated code drift | Criterion 4: the validator compares them |
| Two implementations of one idea (`goal_flow`'s and the helper's) drift apart | Accepted, by the owner's decision not to rewrite `goal_flow`. The helper's tests assert the same receipts and limits `goal_flow` documents, so a difference is visible |
| A runtime plan is used to dodge verification | Skip is recorded with a reason and "without claiming that it was verified", as in `goal_flow`; the summary phase reports skipped units |

## 9. Not verified

- No prototype of the plan tools was built. Part A's claims about targeted
  repair and per-phase generation follow from the design; they were not
  measured.
- `goal_flow`'s mechanism was read, not exercised, for this study.
- The size of the helper in Part B is not estimated.

## 10. Implementation record

Implemented as version 0.2.0, after PRD-273, PRD-271 and PRD-276.

| Item | Where |
|---|---|
| Part A: `PhasePlan` with add, update, remove, transitions, defects, finalize, receipts, payload codec | `create_workflow/plan.py` |
| Part A: the seven design tools; `finalize_design(summary, workflow_name)` | `create_workflow/phase_tools.py`, `toolsets.py` |
| Part A: the plan on the context and in the checkpoint; a post-design checkpoint without one is refused | `create_workflow/state.py`, `workflows/checkpoint.py` |
| Part A: conformance of phases, order, edges, role, mode, turn limit and gate, as warnings naming the phase (PRD-276 makes every contract finding advisory, so criterion 4's "fails" is "warns") | `create_workflow/validation.py`, `plan.py` |
| Part B: `WorkPlan` and the six tools; `describe_work_plan_helper()` teaches it | `workflows/phase_plan.py`, `create_workflow/inspection_tools.py` |

Not done: criterion 5, opening a published workflow's plan and regenerating one
module. Section 7 recommends new workflows first and editing second, because it
needs the trust and republication path. `goal_flow` is untouched (criterion 6).

Tests: `tests/unit/test_create_workflow_plan.py`, `tests/unit/test_phase_plan.py`, and the
design-phase tests in `tests/unit/test_create_workflow.py`.
