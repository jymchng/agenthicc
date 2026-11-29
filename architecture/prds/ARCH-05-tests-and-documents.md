---
title: "ARCH-05: Tests and documents"
status: Proposed
created: 2026-11-29
goals: [fewer lines and files, no regression]
decision_needed: two decisions on documents
---

# ARCH-05 — Tests and documents

Most of the repository is not source code. This PRD covers the rest.

| Area | Files | Lines | Share of all tracked lines |
|---|---|---|---|
| `src/` | 462 | 200,551 | 35% |
| `tests/` | 636 | 160,883 | 28% |
| `prds/` | 409 | 169,303 | 30% |
| `docs/`, `llms-full.txt`, and the rest | about 115 | about 41,000 | 7% |

## Part 1 — Tests

### Shape

| Suite | Files | Lines |
|---|---|---|
| Unit | 384 | 117,342 |
| Integration | 103 | 22,985 |
| E2E | 94 | 17,625 |
| Performance | 5 | 668 |
| Fixtures | 41 | 1,113 |

The ratio of test to source lines is 0.8. That is not a problem in itself and
this PRD does not propose a target ratio.

### What falls out of the other PRDs

| Source | Test lines |
|---|---|
| ARCH-01: tests of unreachable modules | 3,000 to 6,000 |
| ARCH-02: tests of removed duplicate classes | follows the code |
| ARCH-04: tests of moved workflows (if B or C) | about 6,200 |

### Tests named for coverage

41 test files (14,863 lines) have `coverage` or `edge` in their name, for
example `test_coverage_boost.py`, `test_background_remaining_coverage.py`,
`test_config_edge_coverage.py`. The names say they were written to raise a
percentage.

A test written to reach a line can assert behaviour well or assert nothing
useful. This review did not read all 41, so it makes no claim about how many are
weak. It proposes how to find out without guessing:

1. For each file, run a small set of mutations against the source it covers
   (the method used for PRD-270: change one condition, expect a named test to
   fail).
2. A test that fails for no mutation in its target is touching lines without
   checking them. Either give it an assertion or delete it.
3. A test whose assertions duplicate another file's is merged into the file
   named for the behaviour.
4. Rename what remains for the behaviour it checks. A file called
   `test_x_coverage.py` tells the next reader nothing.

Do not delete tests to shrink the suite. The coverage floor is a gate and is
owned in `CODEOWNERS`. The expected outcome is a modest reduction and a clearer
suite, and the number is unknown until step 1 is done.

### Structure

`tests/unit/` holds 384 files in one directory. Mirroring the source packages
(`tests/unit/kernel/`, `tests/unit/tools/`, …) removes no lines but lets a
reader find the tests for a component, which is the same goal as ARCH-03.

## Part 2 — Documents

### `prds/`

409 files, 169,303 lines, 8.5 MB: 84% of the size of `src/`. By status field:

| Status | Files |
|---|---|
| Implemented (all variants) | about 170, 71,583 lines |
| Proposed | 56 |
| Draft | 55 |
| Study, in progress, other, or no status | the rest |

`CLAUDE.md` already says PRDs are "historical and user-visible records, not
current API documentation". An implemented PRD describes a decision that the
code and the changelog now carry.

**Decision needed.** Options:

| Option | Effect | Cost |
|---|---|---|
| Keep all | None | Every search of the repository returns PRD text beside code |
| Move implemented PRDs out of the working tree | About 170 files and 71,600 lines leave; they stay in git history and can be tagged | A reference to an implemented PRD needs a commit or tag to resolve |
| Move all PRDs to a separate repository or a docs site | 409 files leave | Proposals lose their place beside the code they describe |

**Recommendation:** the second. Keep proposed, draft and in-progress PRDs, which
are live work. One test file cites `prds/`; no source file does.

Before moving, check each implemented PRD's "limitations" or "not verified"
section. Those are open facts about the code, not history, and belong in the
guides or in `architecture/`.

### `llms-full.txt`

8,733 lines, written by hand. A gate (`nox -s llms_check`) checks that every
symbol in an `__all__` has a heading in it. `CLAUDE.md` says the entries are
needed "until the checker is replaced by a generated reference".

Hand-maintained API text drifts: the check proves a heading exists, not that the
signature beneath it is right.

**Decision needed.** Generate the signature and docstring sections from the
code, keep hand-written prose only where it adds what a docstring cannot. The
file stops being 8,700 lines someone must keep true, and the check becomes "the
generated file is up to date".

### Overlapping architecture documents

| File | Lines |
|---|---|
| `docs/guides/architecture.md` | 461 |
| `docs/guides/architecture-diagram.md` | 228 |
| `docs/tui-architecture.md` | 34 |
| `architecture/` (17 files) | 1,759 |
| `knowledge/` (8 files) | 1,188 |
| `research/` (2 files) | 277 |

There are now two descriptions of the architecture, in `docs/guides/` and in
`architecture/`, and a third partial one in `knowledge/`. They will drift.

Proposal: `architecture/` is the description of how components fit together.
`docs/guides/architecture.md` keeps only what an operator needs (how to inspect
a running session, troubleshooting) and links to `architecture/` for the rest.
`knowledge/` notes that are still true are folded into the matching
`architecture/` file; the ones that are history go with the implemented PRDs.

`architecture/` is outside `docs/`, so the published site does not include it.
Either add it to `mkdocs.yml` or accept that it is a repository document.
Publishing it is the better choice once it is the single description.

### A tracked artifact

`coverage.json` at the repository root is a 2.5 MB generated report. Covered in
ARCH-01.

## Acceptance criteria

1. No test is deleted without either a mutation result showing it asserts
   nothing, or the deletion of the code it tests.
2. The coverage floor is not lowered.
3. If implemented PRDs move: a tag marks the last commit that contains them, and
   `prds/README.md` says where they went.
4. If `llms-full.txt` is generated: the generator runs in CI and the build fails
   when the file is stale.
5. One description of the architecture remains, and the other documents link to
   it.

## What this PRD does not claim

- It does not claim the test suite is too large.
- It does not claim any particular coverage-named test is weak.
- It does not judge the content of any PRD.
