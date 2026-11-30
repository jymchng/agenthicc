# Workflow composition and agent self-extension (WFC series)

The PRDs that let an agent **enter a workflow and return from it**, **spawn
subagents that run a workflow**, and **extend itself** — create workflows,
tools and skills, have them reloaded, and use them in the same session. The
session validates authored extensions before trusting them, with `stage_only`
available for operator review. The programme study (WFC-00) and PRDs WFC-01 to
WFC-04 are no longer kept in this directory; the table below lists the PRDs that
remain.

| PRD | Title | Outcome | Priority |
|---|---|---|---|
| [WFC-05](WFC-05-session-reload-service.md) | One session reload service for tools, skills, workflows and commands (implemented) | 3, 4, 5 | P0 |
| [WFC-06](WFC-06-create-workflow-activate-complete-reload.md) | `create_workflow`: activate, complete, trust, reload, use (implemented) | 3 | P1 |
| [WFC-07](WFC-07-create-tools-workflow.md) | `create_tools` — rename `make_agenthicc_tool`; one or several tools per run (implemented) | 4 | P0 |
| [WFC-08](WFC-08-live-tool-surface.md) | A live tool surface — new tools callable on the next request (implemented) | 4 | P0 |
| [WFC-09](WFC-09-create-skills-workflow.md) | `create_skills` — author one or several skills (implemented) | 5 | P1 |
| [WFC-10](WFC-10-model-invocable-skills.md) | Model-invocable skills — `list_skills` / `use_skill` on a live surface (implemented) | 5 | P1 |
| [WFC-11](WFC-11-authored-extension-trust-and-provenance.md) | Automatic trust, provenance and rollback for agent-authored extensions (implemented) | 3, 4, 5, 6 | P0 |
| [WFC-12](WFC-12-capability-catalog-and-operator-visibility.md) | A capability catalog for the agent; operator visibility (implemented) | 6 | P1 |
| [WFC-13](WFC-13-end-to-end-acceptance-suite.md) | End-to-end acceptance suite (implemented) | all | P0 |
| [WFC-14](WFC-14-shared-authoring-contract.md) | A shared authoring contract — runner-owned validation, scoped generation, bounded repair (implemented) | 3, 4, 5 | P0 |

The six outcomes (from WFC-00 §1): **1** enter-and-return; **2** subagents run a
workflow; **3** `create_workflow` then reload; **4** `create_tools` then reload
and use; **5** `create_skills` then reload and use; **6** the enhancements these
need to be safe and legible.

## Relationship to other PRDs

- **The series is self-contained.** Validation, generation scoping, the repair
  budget, publication and trust for all three authoring workflows are specified
  in WFC-14, WFC-07, WFC-09 and WFC-11; no other proposal has to land first.
  WFC-14 generalises what `create_workflow` already does (runner-owned verdict,
  scoped writers, a repair counter) so `create_tools` and `create_skills` get it
  too.
- **SUBAGENT series** is unchanged: workflow-running subagents add a task field
  and a worker path and **no** limit, consistent with SUBAGENT-12 and the
  removal of subagent limits.
- **TUIR-04** supplies the loop-lag sampler WFC-05 and WFC-13 reuse.

## Status

WFC-05 through WFC-14 are implemented. Each PRD records its criterion-level
evidence. The [acceptance suite](WFC-13-end-to-end-acceptance-suite.md#7-traceability)
links the PRDs to the end-to-end scenarios.
