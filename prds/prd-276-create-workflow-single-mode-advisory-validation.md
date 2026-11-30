---
title: "PRD-276: create_workflow Validation Has One Mode, and It Advises"
status: "Reverted (2026-11-30)"
version: 0.2.0
created: 2026-11-29
scope: "the generated-workflow validator as a whole: removing its strict/lenient switch so every check always runs, and reporting findings as warnings that do not reject a package"
related_prds:
  - PRD-262 # Canonical package authoring
  - PRD-263 # Patch-oriented repair
  - PRD-271 # Phase-module layout (its layout checks follow this PRD)
  - PRD-273 # Tool surface audit
  - PRD-279 # Resumability gaps (adds the codec to the hard failures)
tags:
  - create_workflow
  - validation
---

> **Reverted on 2026-11-30: the owner reset `src/agenthicc/workflows/create_workflow/` to its state at commit ab27d2d0 (before PRD-271, 272, 273 and 276), so none of the behaviour below is in the tree. Kept as history.**

# PRD-276 — One validation mode, and it advises

## 1. The decision

The owner's decision (2026-11-29), applying to the whole validator and not only
to the layout checks of PRD-271:

1. There is **one mode**. Every check always runs. "Strict" is simply how the
   validator behaves; nothing opts in or out.
2. Validation **warns**. A finding is a warning, not an error.
3. `runner.py` must still be present.
4. Generated workflows do not go through CI and are not expected to.

This PRD works out what that changes, and marks one point where the decision
needs a boundary drawn (section 4).

## 2. Today (measured)

`src/agenthicc/workflows/create_workflow/validation.py`:

| Fact | Value |
|---|---|
| The switch | `strict_cache_contract: bool = False` on `validate_workflow_file` |
| What it controls | Whether five groups of checks run or count: checkpoint topology, error recovery, phase lifecycle, transition-tool contract, prompt-cache contract; plus two result categories |
| Production callers | Three (`runner.py`, `smoke.py`, `inspection_tools.py`). **All three pass `True`** |
| Who uses the lenient default | Tests only: 72 calls in `tests/` do not pass `True` |
| Sites that report an error | 83 |
| Sites that report a warning | 8 |

So half of the decision is already true in practice: every real authoring run
is strict. The lenient mode exists only as a default that tests rely on.

What an error does today, in `create_workflow/runner.py`: the deterministic
report is shown to the validating agent as PASS or FAIL; a failing report means
`approve_workflow` cannot succeed and the author is sent back to regenerate,
until the repair budget runs out and the candidate is discarded.

## 3. Proposal

### 3.1 One mode

Remove the `strict_cache_contract` parameter and every `if strict` branch. All
checks always run. The three production callers lose an argument; the 72 test
calls that relied on the lenient default are updated to expect the findings the
strict checks produce.

Per the project's rule (replace, do not layer): the parameter is deleted, not
kept as an ignored argument.

### 3.2 Findings are warnings

Every contract finding (checkpoint codec, resume, error recovery, phase
lifecycle, transition tools, prompt cache, capabilities, optional integrations,
question policy, phase metadata, and PRD-271's layout checks) is reported as a
warning.

Consequences, stated plainly because they are the point of the decision:

- The deterministic result no longer blocks approval. The validating agent
  reads the warnings and decides to approve or to send the package back.
- A package can be published with known contract warnings. They are recorded in
  the publication receipt and shown in the summary, so the owner sees what was
  accepted.
- The repair loop is driven by the validating agent's judgement, not by a
  failing report.

### 3.3 The report

One list of findings, each with a category and the file it concerns, ordered by
category. The result is `pass` (no findings) or `warning`. The categories
reported today stay, so existing consumers of the report keep their keys.

## 4. The boundary that needs your confirmation

"Always a warning" has one case where taking it literally would publish
something that cannot run. Some findings are not opinions about quality; they
mean the package cannot be loaded at all:

| Finding | Today | Why it differs |
|---|---|---|
| No `runner.py` | Error | You have said this stays required |
| A file is not valid Python (syntax error) | Error | The loader cannot import it |
| A symlink in the package, or a path outside the project | Error | A safety rule of the authoring root, not a style rule |
| Importing the package raises | Error | The registry cannot load the workflow |
| No `WorkflowPlugin` subclass, or its `name` does not match | Error | There is nothing to register |
| The smoke run cannot construct the runner | Error (from `smoke.py`) | The workflow cannot start |
| A custom runner context with no working checkpoint codec | Error | The workflow cannot be resumed after any interruption. Added by PRD-279: all workflows must be resumable |

**Recommendation:** keep exactly these seven as hard failures, under the name
"unloadable", and make everything else a warning. This is not a second mode:
it is one mode with one rule, "a package that cannot be loaded is not
published". It is the same reasoning by which `runner.py` stays required.

If you want these to be warnings too, the consequence is that `create_workflow`
can publish a workflow that then fails to appear in `/workflow`, or fails on its
first turn. The PRD is written so that either choice is a one-line change in the
classification table.

## 5. Acceptance criteria

1. `validate_workflow_file` has no strictness parameter; `grep -rn
   "strict_cache_contract" src/ tests/ docs/` returns nothing.
2. Every check runs on every validation.
3. A package with contract findings validates with result `warning`, and can be
   approved and published.
4. The publication receipt and the summary list the warnings that were accepted.
5. A package that is unloadable (section 4) is not published, with the reason
   named. (If the owner chooses otherwise, this criterion is removed.)
6. `runner.py` is still required.
7. PRD-271's layout checks appear in the same report, as warnings.
8. The shipped template produces no finding.

## 6. Decisions for the owner

| Decision | Options | Recommendation |
|---|---|---|
| The unloadable floor (section 4) | Keep those seven as failures; or warn on everything | Keep them |
| Should the validating agent be told to send a package back when warnings are serious? | Leave to its judgement; or name some warnings as "should fix" in its prompt | Name a short list (resume and checkpoint findings), still advisory |
| Record accepted warnings on the published workflow? | Receipt and summary only; or also shown in `/workflow` | Receipt and summary |

## 7. Risks

| Risk | Mitigation |
|---|---|
| A workflow with a broken resume or checkpoint contract is published and loses a run later | The warning is recorded and shown at publication; the validating agent's prompt names these as "should fix" |
| Warnings are ignored because nothing fails | One report, ordered by category, repeated in the summary the user reads |
| 72 tests change expectation | They move to the single behaviour in the same change; no test keeps a lenient path |
| Authors' and agents' prompts still say "errors" | PRD-273's prompt-versus-tool test covers the wording |

## 8. Not verified

- Which of today's 83 error sites fall in each row of section 4. The table was
  built from the validator's structure; the per-site classification is part of
  the implementation.
- How often a real authoring run today is rejected by a contract error that a
  human would have accepted. No authoring history was examined.
- The effect on the repair budget when the report can no longer fail.

## 9. Implementation record

Implemented as version 0.2.0 with the section 4 recommendation (the owner's
choice on the unloadable floor was not recorded, so the recommended seven stay
failures; the classification is one place in `validation.py`).

- `strict_cache_contract` is deleted; `grep -rn strict_cache_contract src/ tests/ docs/` finds nothing.
- `ValidationReport.errors` holds only unloadable findings; `warnings` holds the rest; `result` is `PASS`, `WARNING` or `FAIL`.
- The publication receipt and the summary carry `accepted_warnings` (`create_workflow/runner.py`, `state.py`).
- The generation and validation prompts name resume and checkpoint warnings as "should fix", still advisory.
- Tests moved to the single behaviour; the e2e and integration fixtures that used a dangling edge as the "broken" file now use a plugin named for a different workflow, which is unloadable.
- Not verified: how the repair budget behaves in real runs now that most findings cannot fail a report.
