# Architecture review

This directory is the evaluation that follows the study in
[`architecture/`](../README.md). It answers one question: how can the repository
get smaller and its components more clearly separated without losing a feature?

Measured on `main` at `750d00b`, 2026-11-29. Every number here was produced by a
command run against the code; the method is in
[ARCH-00](ARCH-00-evaluation.md).

## The three goals

1. **Minimal regressions.** Every feature is preserved.
2. **Fewer lines and files.**
3. **Clear roles and responsibilities** between components.

## Verdict in one page

The code is in better shape than its size suggests. Exact duplication is rare
(four duplicated function bodies in 200,000 lines) and the layering is mostly
sound. The size comes from five specific places, in order of how safely they
can be reduced:

| # | Finding | Lines that can go | Risk to features | PRD |
|---|---|---|---|---|
| 1 | Code no user path can reach: modules imported only by tests, and one 2.5 MB tracked build artifact | about 3,900 source, 3,000 to 6,000 test | None: nothing reachable is removed | [ARCH-01](ARCH-01-remove-unreachable-code.md) |
| 2 | Concepts implemented twice: two mode systems, tools declared twice, two `ReconstructSiteRunner` classes, kernel effects nothing executes, legacy read paths | about 1,900 to 2,500 source | Low, with the tests named in the PRD | [ARCH-02](ARCH-02-one-implementation-per-concept.md) |
| 3 | Responsibilities in the wrong place: a 12-package import cycle that two module moves shrink to 9; non-presentation services inside the TUI package; one 5,400-line class | About zero (this is about clarity) | Low: moves and splits, no behaviour change | [ARCH-03](ARCH-03-component-boundaries.md) |
| 4 | About 20,000 lines of site-rebuilding and book-writing workflows inside the core package | about 20,300 source, 6,200 test | **Needs your decision**: a feature moves to a separate package | [ARCH-04](ARCH-04-domain-workflows-out-of-core.md) |
| 5 | Non-code bulk: 169,000 lines of PRDs, a hand-maintained 8,700-line API file, tests written to raise coverage | up to about 180,000, mostly documents | None to features; **needs your decision** on history | [ARCH-05](ARCH-05-tests-and-documents.md) |

[ARCH-06](ARCH-06-regression-safety.md) is the safety net all of them depend on,
and the order to do them in.

## What can be done without asking you anything

ARCH-01, ARCH-02 and ARCH-03. Together they remove roughly 5,800 to 6,400 source
lines and 3,000 to 6,000 test lines, delete about a dozen files, and shrink the
main import cycle from twelve packages to nine. None of them removes anything a user can reach.

## What needs a decision from you

| Decision | Options | Recommendation |
|---|---|---|
| ARCH-04: domain workflows | Keep in core; a second package in this repository; or a separate repository | A separate distribution. It is the single largest reduction in source. It needs one small prerequisite: discovering workflows from an installed package, which does not exist yet. |
| ARCH-05: implemented PRDs | Keep all 409 files; or move implemented ones out of the working tree (they stay in git history) | Move implemented ones out; keep proposed and draft. |
| ARCH-05: `llms-full.txt` | Keep writing it by hand; or generate it | Generate it. `CLAUDE.md` already anticipates this. |

## Files

| File | Contents |
|---|---|
| [ARCH-00-evaluation.md](ARCH-00-evaluation.md) | Baseline numbers, method, scorecard against the three goals, what was checked and not found |
| [ARCH-01-remove-unreachable-code.md](ARCH-01-remove-unreachable-code.md) | Each unreachable module with the evidence that it is unreachable |
| [ARCH-02-one-implementation-per-concept.md](ARCH-02-one-implementation-per-concept.md) | Each duplicated concept, which side stays, and why |
| [ARCH-03-component-boundaries.md](ARCH-03-component-boundaries.md) | Misplaced modules, the import cycle, oversized classes and functions |
| [ARCH-04-domain-workflows-out-of-core.md](ARCH-04-domain-workflows-out-of-core.md) | The domain workflows, the options and their costs |
| [ARCH-05-tests-and-documents.md](ARCH-05-tests-and-documents.md) | Test suite shape, PRD history, generated documentation |
| [ARCH-06-regression-safety.md](ARCH-06-regression-safety.md) | The feature manifest, the gates, the order of work |

## Status

All seven documents are **proposed**. Nothing in the source tree has been changed
by this review, apart from three corrections to the architecture study that the
review itself disproved (listed in ARCH-00).
