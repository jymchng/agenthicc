---
title: "PRD-273: Bring the create_workflow Tool Surface Up to Date"
status: "Reverted (2026-11-30)"
version: 0.2.0
created: 2026-11-29
scope: "an audit of every tool and prompt create_workflow gives its authoring agent, against the live API, with the fixes each finding needs"
related_prds:
  - PRD-258 # Record-only transition tools
  - PRD-262 # Canonical package authoring
  - PRD-263 # Patch-oriented repair (proposed)
  - PRD-271 # One module per phase
  - PRD-272 # Editable phase plans
tags:
  - create_workflow
  - authoring
  - tools
---

> **Reverted on 2026-11-30: the owner reset `src/agenthicc/workflows/create_workflow/` to its state at commit ab27d2d0 (before PRD-271, 272, 273 and 276), so none of the behaviour below is in the tree. Kept as history.**

# PRD-273 — create_workflow tool surface audit

## 1. Method

Every inspection tool was called and its output compared with the live API.
The prompts were read against the tools actually handed to each phase. Measured
on `main` at `750d00b`.

## 2. What is up to date

Recorded first, because the reference tools are in good shape and should not be
"fixed".

| Tool | Checked against | Result |
|---|---|---|
| `describe_phasespec` | The 20 fields of `PhaseSpec` | All 20 documented |
| `list_tool_capabilities` | The 9 members of `ToolCapability` | All 9 listed |
| `list_agent_roles` | `PhaseRole` | All 8 roles, with their default capabilities |
| `show_workflow_template` | `validate_workflow_file`, strict authored mode | Passes every category |
| `describe_transition_tool_pattern` | PRD-258's record-only contract | Consistent |
| Every inspection tool | Named in the runner's design prompt | All 13, plus the 2 snapshot tools |

## 3. Findings

### F1. The plugin declares a second, stale copy of every phase prompt

`definition.py` gives each `PhaseSpec` a `system_prompt_override`.
`CreateWorkflowRunner` does not send those: it uses its own constants
(`_DESIGN_PROMPT`, `_GENERATE_PROMPT`, …). The two copies have drifted:

| Topic | `definition.py` | `runner.py` (what the model gets) |
|---|---|---|
| Completion tool | `mark_generation_complete(summary, path)` | `mark_generation_complete(summary)`, "no path" |
| Lifecycle tools | Not mentioned | `describe_phase_lifecycle()`, `show_phase_lifecycle_template()` |
| Session tools | Not mentioned | `describe_authoring_session()`, `explain_authoring_tool_access()` |

The real tool takes one argument (`phase_tools.py`). The declared prompt is
wrong, and it is the copy a reader of the plugin, or any surface that shows
phase metadata, sees.

**Fix:** one source. The plugin's `PhaseSpec` prompts are built from the same
constants the runner sends, or are reduced to one line that says the runner owns
the prompt. A test asserts they cannot differ.

### F2. A tool is advertised in a phase where it cannot be used

`validate_workflow_cache_contract(path)` validates a package on disk.

- The design prompt lists it. In the design phase no file exists, by rule.
- The generation phase, where files exist, does not get it: generation keeps
  only inspection tools whose capability set is exactly `{read}`, and this tool
  is `{read, execute}`. 12 of 13 are offered; this is the one dropped.

So the author is told about a self-check it can never run before handing over.

**Fix:** offer it in generation (it only reads and imports the author's own
pending package, which validation does anyway), and remove it from the design
prompt. With PRD-271 it becomes the way to check one phase module at a time.

### F3. Two tools return the same 27,000 characters

`show_workflow_template()` and `show_example_workflow()` (default style) return
identical source. The design prompt recommends both. An author that follows the
prompt spends the tokens twice.

**Fix:** keep `show_workflow_template` for the runner layout;
`show_example_workflow` keeps only what is different (the declarative style, or
a second, contrasting example).

### F4. The snapshot tools are selected by position

`runner.py` appends the two session tools with
`make_inspection_tools(snapshot=...)[-2:]`, in both the design and generation
phases. Adding a tool to the end of that list would silently swap what is
offered.

**Fix:** return them by name (a second factory, or a mapping).

### F5. Generation can write but cannot edit, move or delete

The generation phase has `write_file`, `append_file`, `make_directory` and
`read_file` (`workflows/authoring/scoped_tools.py`).

| Missing | Consequence |
|---|---|
| Replace or patch within a file | Any fix is a whole-file rewrite. PRD-263 proposes this and is still "Proposed" |
| Delete a file | A module written by mistake, or made obsolete by a redesign, stays in the published package |
| Move or rename | Restructuring means rewrite plus an orphan |
| List the package | The author cannot see what is on disk without reading files it already knows the names of |

**Fix:** add scoped `replace_in_file`, `delete_file` and `list_files` to the
authoring root, with the same ownership check the writers use. This is the
tooling half of PRD-263 and a prerequisite for repairing one phase module
(PRD-271).

### F6. The layout guidance is out of date with what the loader accepts

Covered in full by PRD-271: `_RUNNER_GUIDE` says to write the runner "INSIDE THE
SAME FILE", the generation prompt prescribes chunked appends to `runner.py`, the
template is one 627-line file, and the reference implementations named by
`describe_runner_pattern` are 1,107 and 2,081 lines. The loader and validator
already accept multi-module packages (measured in PRD-271, section 2.3).

### F7. No guidance on runtime plans

Covered by PRD-272: nothing in the tool surface describes `goal_flow`'s editable
plan, so an author who needs one has to discover and re-implement it.

### F8. The validator has no notion of size

`validation.py` checks contracts, not shape. The only limits are 1,000,000 bytes
per file and 4,000,000 per package (`authoring.py`). A 4,180-line `runner.py`
is 182 KB and passes. PRD-271 (section 3.4) adds layout checks that always run and
only warn, by the owner's decision.

### F9. The user guide documents the procedure being replaced

`docs/guides/workflows.md` describes the chunked `runner.py` write as intended
behaviour, and `docs/guides/custom-workflows-and-config.md` shows a layout of
`runner.py` plus an optional `tools.py`. Both change with PRD-271.

## 4. Order

| Step | Finding | Depends on |
|---|---|---|
| 1 | F1, F3, F4 | Nothing. Small, independent |
| 2 | F2 | Nothing |
| 3 | F5 | Nothing; unblocks PRD-263 and PRD-271's repair |
| 4 | F6, F8, F9 | PRD-271 |
| 5 | F7 | PRD-272 Part B |

Steps 1 to 3 are worth doing even if PRD-271 and PRD-272 are declined.

## 5. Acceptance criteria

1. One definition of each phase prompt; a test fails if the plugin's declared
   prompt and the runner's sent prompt disagree.
2. Every tool named in a phase's prompt is in that phase's tool list, and every
   tool in the list that the author should use is named. A test builds each
   phase's tool list and checks the prompt against it.
3. No two inspection tools return the same payload.
4. The session tools are selected by name.
5. The generation phase can replace text in a file, delete a file and list the
   package, each refused outside the run's own authoring root.
6. The existing reference checks in section 2 are kept as tests, so the tools
   that are current stay current: `PhaseSpec` fields, capabilities and roles are
   compared with the live types.

## 6. Not verified

- Whether `definition.py`'s declared prompts are displayed anywhere to a user.
  They are not what the runner sends to the model; where else they surface was
  not traced.
- The browser tool descriptions (`describe_cloakbrowser_tools`,
  `describe_playwright_tools`) were called and returned data, but their content
  was not compared with the live browser tool schemas.
- The validation and summary phases' tool lists were read, not exercised.
- No authoring run was performed for this audit.

## 7. Implementation record

Shipped as 0.2.0: findings F1 to F5, the part of F9 that does not depend on
PRD-271, and one defect found while building the test for criterion 2. All six
acceptance criteria are met. F6, F7, F8 and the rest of F9 are not in this
change; they are listed at the end with the PRD that owns each.

### 7.1 What shipped

| Finding | What changed | Where |
|---|---|---|
| F1 | One definition of each phase prompt: `PHASE_PROMPTS` and `PHASE_REMINDERS`. The plugin declares `PHASE_PROMPTS[name]` as each `system_prompt_override`; the runner sends the same string, then the run's dynamic context. The plugin's four prompt literals are deleted; the runner's prompt constants and its two guide strings moved to `prompts.py` | `create_workflow/prompts.py` (new), `definition.py`, `runner.py` |
| F2 | `validate_workflow_cache_contract()` is built by `make_package_check_tools(lease, available_integrations)` and offered in generation. It takes no path: it checks the run's own pending package with the settings the validation phase uses (strict, authored, the session's integration summary) and refuses when the run no longer owns the package. It is gone from `make_inspection_tools()` and from the design prompt. Generation's "capability set is exactly `{read}`" filter is deleted | `inspection_tools.py`, `toolsets.py`, `prompts.py` |
| F3 | `show_workflow_template()` is the one custom-runner template. `show_example_workflow()` returns only the declarative example and takes no `style` argument | `inspection_tools.py` |
| F4 | `make_session_tools(snapshot)` returns the two session tools. `make_inspection_tools()` takes no argument. The runner adds them through `_with_session_tools`; no list is sliced | `inspection_tools.py`, `runner.py` |
| F5 | `make_scoped_editor_tools`: the four writer tools plus `list_files()`, `replace_in_file(path, old, new, replace_all=False)` and `delete_file(path)`, over one root, one lock and the writers' path, suffix, symlink, size and ownership checks. `delete_file` refuses a `protected` path; generation protects `runner.py`. The workspace policy knows the two new tool names' path arguments | `workflows/authoring/scoped_tools.py`, `tools/workspace_access.py` |
| Criterion 2 | Each phase's tool list has one definition: `design_toolset`, `generation_toolset`, `validation_toolset`, `summary_toolset`. The runner builds every turn's tools from them | `create_workflow/toolsets.py` (new), `runner.py` |
| F9, in part | The guides describe the tools of each phase, the revision tools and the self-check, and say that a package may hold any modules `runner.py` imports | `docs/guides/workflows.md`, `docs/guides/custom-workflows-and-config.md`, `docs/guides/security.md`, `docs/reference/workflow-review.md`, `README.md`, `llms.txt`, `llms-full.txt`, `CHANGELOG.md` |

Also corrected, because the same sentence was wrong: the validator's
"no package path was recorded" message told the author to call
`mark_generation_complete(summary, path)` (`validation.py`).

### 7.2 A defect the audit did not list

The design and generation prompts name `list_agenthicc_docs()`,
`read_agenthicc_doc()`, `search_agenthicc_docs()`, `inspect_agenthicc_source()`
and `search_agenthicc_source()`. A create_workflow turn passes
`allowed_tool_names` equal to the names in its own tool list, and those five
were not in the list, so the model was told to call tools it was not offered.
Section 2 checked that every inspection tool is named in the design prompt. It
did not check the converse, that every tool a prompt names is offered.

Measured before the change: a registry built from the design list contained the
five tools, and the turn's name filter left none of them visible. They are now
in the design and generation lists (`toolsets._reference_tools`), and
`tests/e2e/self_extension/test_s03_create_workflow.py` requires them in the tool
schemas a real turn sends to its provider.

### 7.3 Differences from the proposal

| Proposal | Shipped | Why |
|---|---|---|
| F1: prompts "built from the same constants … or reduced to one line" | The same constants | A one-line stub would leave the plugin's metadata saying nothing |
| F2: `validate_workflow_cache_contract(path)` | No `path` argument | The runner owns the target, as for `mark_generation_complete`. A path would let the author validate, and so import, something other than its own package |
| F2: the tool stays as it is | It also passes `expected_name`, `authored=True` and the integration summary | So the self-check reports what the validation phase will report, not a weaker check |
| F5: "the same ownership check the writers use" | The same check, plus the workspace policy's `delete` operation for `delete_file` | The policy already separates delete from write |
| Browser descriptions carried an `effective_session` key | Removed | It could only be filled from a snapshot, and the snapshot-built copies of those tools were the ones the `[-2:]` slice threw away. The key was always `{}` |
| `show_workflow_template` returned `path` = the `runner.py` file | `path` is the package directory; `entry_point` is the file | It now carries the fields `show_example_workflow` returned for the runner style |

### 7.4 Tests

`tests/unit/test_create_workflow_tool_surface.py` (new) has one group per
acceptance criterion. It drives a whole authoring run through the real runner
with the provider turn replaced, records the prompt and the tool list each phase
was given, and checks:

1. The declared prompt is the sent prompt, for every phase; neither the plugin
   module nor the runner module holds prompt text.
2. Each phase's list equals what its builder returns. Every `name(` in a prompt
   or reminder is a tool its phase carries, or a listed name of generated-workflow
   code. No prompt mentions, even without parentheses, a tool that only another
   phase or the session's built-in registry carries. A prompt names every
   authoring tool its phase carries. The check is shown to catch F2's original
   sentence and a misspelt tool.
3. The twelve inspection tools return twelve different payloads, and no two
   return the same source.
4. The session tools come from their own factory, are exactly the two named
   tools, and only design and generation carry them.
5. Generation lists, edits and deletes inside its package; cannot delete
   `runner.py`; and each revision tool is refused for a traversal, an absolute
   path, the runner's marker, a foreign suffix, and after the pending marker is
   gone.
6. `PhaseSpec` fields, `ToolCapability` members and `PhaseRole` values with their
   default capabilities are compared with the live types, in order. The template
   passes strict authored validation with no warning.

`tests/unit/test_authoring_contract.py` covers the scoped tools on their own:
each factory's tool names, exact-once replacement and its refusals, deletion and
the file limit, the listing, paths outside the root, symlinks, the ownership
check, and the workspace policy.

`tests/unit/test_create_workflow.py`, the two `show_example_workflow` callers in
`tests/integration` and `tests/e2e`, and the edge-coverage test were moved to
the new tool shapes.

Mutations, each run and caught by the named test:

| Mutation | Failing test |
|---|---|
| The plugin declares a different string for one phase | `test_the_declared_prompt_is_the_prompt_the_runner_sends` |
| The runner sends text before the declared prompt | the same test |
| The design prompt names the package check again | `test_a_prompt_names_only_tools_its_phase_carries[design]` |
| Generation loses the package check | `test_a_prompt_names_only_tools_its_phase_carries[generate]`, `test_a_tool_is_offered_in_the_phase_where_it_can_be_used` |
| The introspection tools are left out of the reference list | `test_a_prompt_names_only_tools_its_phase_carries[design]`, `test_a_tool_is_offered_in_the_phase_where_it_can_be_used` |
| The generation reminder names a misspelt tool | `test_a_prompt_names_only_tools_its_phase_carries[generate]` |
| The generation prompt stops naming `list_files()` | `test_a_prompt_names_every_authoring_tool_its_phase_carries[generate]` |
| `show_example_workflow` returns the runner template again | `test_no_two_inspection_tools_return_the_same_payload`, `test_the_template_and_the_example_are_different_workflows` |
| Only one session tool is appended | `test_session_tools_are_exactly_the_two_named_tools` |
| `delete_file` ignores the protected entry point | `test_generation_cannot_delete_the_entry_point`, `test_scoped_delete_removes_one_file_and_keeps_the_protected_one` |
| `replace_in_file` accepts text that occurs twice | `test_scoped_replace_edits_one_exact_occurrence` |
| `list_files` skips the ownership check | `test_revision_tools_stop_when_the_run_no_longer_owns_the_package`, `test_scoped_revision_tools_run_the_writers_ownership_check` |
| The package check skips the ownership check | `test_generation_capabilities_and_self_check` |
| The listing includes the runner's marker | `test_generation_lists_edits_and_deletes_its_package`, `test_scoped_listing_reports_authored_files_only` |

One mutation was missed on its first run: with the package check removed from
generation, the generation prompt still named it and the "names only" test
passed, because that test recognised a tool only if some phase carried it. The
test now treats every `name(` in a prompt as a tool unless the name is in an
explicit list of generated-workflow code (`_WORKFLOW_API`, seventeen names such
as `run_phase` and `build_runner`). A later prompt edit that mentions new code
adds its name to that list; anything else has to be a tool the phase carries.

### 7.5 Not shipped

| Item | Reason |
|---|---|
| F6: the layout guidance ("INSIDE THE SAME FILE", the chunked-append procedure, the 627-line template) | PRD-271. The text was moved to `prompts.py` unchanged so PRD-271 edits one place |
| F7: guidance on runtime plans | PRD-272 |
| F8: size and layout checks in the validator | PRD-271 |
| F9: removing the chunked-write paragraph from `docs/guides/workflows.md` | The generation prompt still prescribes chunked writes, so the guide still has to describe them. Both change with PRD-271 |
| A move or rename tool | The fix in F5 names three tools. A rename is a write and a delete, and the delete leaves no orphan |
| `remove_empty_directory`, repair-only exposure, line counts and hashes in the listing, the repair-start identity check | PRD-263, which stays proposed. A directory emptied by `delete_file` remains; it holds no file, so it is not in the package manifest |
| The revision tools in `create_tools` and `create_skills` | Not in this PRD's scope. They keep `make_scoped_writer_tools`, unchanged |

### 7.6 Not verified

- A live model's behaviour. The tests prove what a phase is offered and told,
  not that a model then edits in place or runs the self-check.
- `validate_workflow_cache_contract` under Safe mode's approval prompt. Its
  capabilities (`read`, `execute`) are asserted; the prompt itself was not
  exercised.
- The tools a turn offers its provider were checked in one scripted session,
  in Yolo mode. Safe was not run through a provider turn.
- The new scoped tools on Windows. Their tests ran on Linux only.
- Where else a declared prompt surfaces (section 6). A search of `src/` finds
  one reader of `PhaseSpec.system_prompt_override`, the generic runner in
  `workflows/default/runner.py`, which create_workflow does not use. That is a
  static search, not a trace of a running session.
- The browser tool descriptions against the live browser schemas (section 6):
  unchanged, still not compared.
