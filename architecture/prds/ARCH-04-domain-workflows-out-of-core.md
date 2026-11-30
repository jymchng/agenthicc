---
title: "ARCH-04: Decide whether domain workflows belong in the core package"
status: Proposed
created: 2026-11-29
goals: [fewer lines and files, clear responsibilities]
decision_needed: the owner must choose an option
---

# ARCH-04 — Domain workflows out of core

## The observation

agenthicc is an agent runtime. Its `workflows/` package contains two different
kinds of thing:

| Kind | Packages | Lines |
|---|---|---|
| The engine | `plugin.py`, `registry.py`, `loader.py`, `checkpoint.py`, `phase_lifecycle.py`, `stack_tools.py`, `config.py`, `default/` | about 5,000 |
| Workflows about developing software with the runtime | `code_plan`, `parallel_code_plan`, `goal_flow`, `create_workflow`, `create_tools`, `create_skills`, `authoring` | about 17,300 |
| Workflows about a subject that is not the runtime | `reconstruct_site`, `make_book`, `ui_ux_pro_max`, `site_imitate`, `copy_website`, `name_that_ui.py` | about 20,300 |

The third group is 10% of all source lines. It rebuilds websites from a browser
session and writes and typesets books. `make_book` ships a 365-line build script
for one particular book, kept byte-for-byte as a reference, and a prose-voice
module.

| Workflow | Source lines | Test files | Test lines |
|---|---|---|---|
| `reconstruct_site` | 10,037 | 8 | 1,493 |
| `make_book` | 4,895 | 7 | 2,019 |
| `ui_ux_pro_max` | 2,678 | 3 | 2,548 |
| `site_imitate` (with `name_that_ui.py`) | 1,528 | 1 | 128 |
| `copy_website` | 1,142 | 0 | 0 |
| Total | about 20,300 | 19 | about 6,200 |

`copy_website` has no test file of its own.

## Why it matters for the three goals

- **Size.** It is the largest single reduction available in source code.
- **Responsibilities.** The core package's tests, type checks, coverage floor
  and first-prompt budget all carry these workflows. A change to the workflow
  engine must keep a book-typesetting state machine green.
- **Regressions.** These are features. Removing them from the repository is a
  regression unless they remain installable and loadable. That is why this PRD
  is a decision and not a default.

## Options

### Option A — Keep everything in core

No change. Cost: the 20,300 lines stay in every gate. Choose this if these
workflows are the product, not examples of it.

### Option B — A separate distribution in the same repository

Move the five workflows to a second package directory with its own
`pyproject.toml` (a workspace member), published as `agenthicc-workflows`.

- Repository lines do not fall. Core package lines fall by 20,300.
- Core gates stop carrying the workflows; the second package has its own.
- Goal 2 as stated (repository lines and files) is **not** met by this option.

### Option C — A separate repository

Move the five workflows to their own repository and distribution.

- Repository lines fall by about 26,500 (source and tests) and about 45 files.
- The workflows keep their history through `git filter-repo`.
- Cost: a second repository to release, and a compatibility contract between
  the two (the workflow plugin API becomes a public interface in fact).

### Recommendation

Option C if the goal is a smaller repository, with Option B as the first step
toward it: the code that must change is the same, and B can be reversed.

## What has to exist first, whichever of B or C

The architecture study said workflows are loaded "by one registry and one
discovery convention". That is true for directories and for built-in
descriptors. It is **not** yet true for an installed package:

- `workflows/registry.py` knows built-ins from a fixed tuple of descriptors.
- `workflows/loader.py` scans `~/.agenthicc/workflows/` and
  `.agenthicc/workflows/`.
- Nothing discovers a workflow from an installed distribution; there is no
  entry-point lookup anywhere in the package.

So one small feature is a prerequisite: built-in descriptors contributed by an
installed distribution through an entry-point group. It must stay lazy (listing
workflows must not import them), which the existing descriptor type already
supports.

Other couplings to cut first, each measured:

| Coupling | Where | Action |
|---|---|---|
| `reconstruct_site` is two classes in an inheritance pair | ARCH-02 item 3 | Collapse first |
| `workflows/create_workflow/inspection_tools.py` and `runner.py` import the browser tool packages | `tools/playwright`, `tools/cloakbrowser` | Leave: they are core tools |
| `reconstruct_site/evidence.py` imports the browser tools | same | Moves with the workflow; depends on core's public tool API |
| The `book` extra (`Pillow`) exists for `make_book` | `pyproject.toml` | Moves to the new distribution |
| `pyproject.toml` omits `make_book/build_book.py` from a check | `pyproject.toml` | Moves |
| Site workflows subclass `CodePlanRunner` | `phase_impl.py` | `CodePlanRunner` becomes part of the public workflow API, or the subclassing is replaced by composition |

The last row is the real cost. Today a domain workflow reaches into a core
runner's private methods. Moving it out forces that interface to be named, which
is the responsibility question this review is about.

## How "no regression" is shown

1. Before the move, record for each of the five workflows: its descriptor, its
   phases, its mode bindings, its parameters and the tools each phase is given.
   This is the workflow section of the ARCH-06 manifest.
2. After the move, with the new distribution installed, the same manifest is
   produced from the registry.
3. The workflows' own tests move with them and pass against the released core.
4. A core test proves the entry-point path with a tiny fixture distribution, so
   the mechanism is covered without the real workflows.

## Acceptance criteria (for B or C)

1. `agenthicc workflows list` shows the same eleven workflows with the new
   distribution installed, and six without it.
2. The workflow manifest is identical before and after.
3. No module under `src/agenthicc` imports the moved packages.
4. The core package's coverage floor is re-baselined once, with the reason
   recorded, and not lowered.
5. `docs/guides/workflows.md` says which workflows ship where.

## What to decide

- A, B or C.
- If B or C: is the workflow plugin API ready to be a public contract? If not,
  B is the honest choice until it is.
- Whether `ui_ux_pro_max` belongs with the site workflows or with the
  development workflows. It designs and implements interfaces, which is closer
  to software development than the others; this PRD lists it with the domain
  group because of its size and subject, and that placement is a judgement.
