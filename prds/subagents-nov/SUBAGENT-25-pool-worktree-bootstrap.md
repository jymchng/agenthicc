---
title: "SUBAGENT-25: Bring git-ignored files and a trusted setup step into pool worktrees"
status: Implemented
version: 1.0.0
date: 2026-11-30
priority: P2
related_prds:
  - SUBAGENT-15
  - SUBAGENT-20
  - SUBAGENT-24
  - prd-229
issue: https://github.com/jymchng/agenthicc/issues/64
---

# SUBAGENT-25 — Bring git-ignored files and a trusted setup step into pool worktrees

Proposal E11 of [SUBAGENT-20](SUBAGENT-20-capability-gaps-and-enhancements.md),
labelled `should-implement` by the owner. The issue asks for a decision between
two mechanisms. This PRD makes it.

## Problem

A pool worktree ([SUBAGENT-15](../SUBAGENT-15-worktree-isolated-parallel-implementation.md))
is a bare checkout of a snapshot of the parent's workspace: the tracked files and
the untracked, non-ignored ones. Everything git ignores is missing. A worker that
runs the project's tests there has no `.env`, no local config, no installed
dependencies, and either fails for a reason unrelated to its task or goes looking
for a way around the isolation. SUBAGENT-15 recorded this ("a trusted
`WorktreeEnvironment` manifest hook is future work") and the guide tells
operators to rely on on-demand tooling.

## Current behavior and diagnosis

Source baseline is `8517ab0` plus SUBAGENT-24.

1. `PoolIsolation.prepare` creates each worktree with `WorktreeManager.create`
   from `snapshot_commit`, which builds its tree through a temporary index with
   `git add -A`; ignored files are excluded by construction.
2. `worktrees/environment.py` (PRD-229) already provides what a setup step needs:
   a validated manifest (`.agenthicc/environment.toml`), a user-local trust record
   bound to the repository's git common directory and the manifest's SHA-256
   digest, Bubblewrap isolation that fails closed (`sandbox_unavailable`), timeouts,
   network declarations, caches, bounded redacted output, and cancellation.
   It is wired to the *durable* worker system only.
3. Claude Code and Qoder copy files listed in a `.worktreeinclude`
   ([issue](https://github.com/jymchng/agenthicc/issues/64) cites the sources).
   Nothing in agenthicc reads such a list.

## Decision

Both mechanisms, because they solve different problems, each kept narrow.

| Need | Mechanism | Why not the other |
|---|---|---|
| Small, project-specific, git-ignored **files**: `.env`, `config/*.local`, a dev certificate | `.worktreeinclude`: copy | A setup command cannot reach the parent's checkout. Its sandbox binds only the worktree, and it should not be given the parent. |
| **Dependencies and build outputs**: `.venv`, `node_modules`, generated code | The trusted `[[setup]]` steps of the existing manifest | A copied virtualenv is not relocatable (absolute paths), and `node_modules` is far past any sane copy bound. |

Reusing the PRD-229 manifest rather than adding a second "worktree setup" file
means one place to review, one trust record, one sandbox, and a project that
already prepared durable workers gets pool workers prepared for free.

### Trust and secrets

- **Setup runs only when trusted.** The pool never approves a manifest. It loads
  the parent's manifest, asks `EnvironmentTrustStore.is_trusted` (digest and
  repository identity), and runs each worktree's steps with `approved=False` and
  `expected_manifest_digest` set to the reviewed digest. An untrusted or edited
  manifest means setup is **skipped, not failed**: the worktrees still isolate the
  workers (the main value of SUBAGENT-15), and the pool digest carries a note
  naming the fix (`agenthicc worktrees trust . --confirm`). Failing the pool for an
  untrusted manifest would turn a project that merely has a manifest into one that
  loses isolation.
- **A trusted setup that cannot run fails closed.** A failing step, a timeout, a
  cancellation, Bubblewrap missing, or an invalid manifest refuses the worktrees:
  `prepare` raises `IsolationError` naming the step and its output, and removes
  every worktree it made. The pool then follows the existing isolation contract:
  refused under `subagents.isolation = "worktree"`, shared with a digest note under
  `auto`. A setup that did not run is never presented as one that did.
- **Copying is bounded and cannot leave the repository.** The list is a set of git
  glob pathspecs resolved by `git ls-files --others --ignored --exclude-standard`,
  so only files git itself calls ignored are candidates. Patterns that are
  absolute, contain `..` or `.git`, start with `:` `!` `~`, or contain a backslash
  are errors. Symlinks and non-regular files are skipped, never followed. Files are
  opened with `O_NOFOLLOW` and created with `O_EXCL`, the target's parent must
  resolve inside the worktree, and per-file (8 MiB), count (256) and total (32 MiB)
  limits turn a careless pattern into an error rather than a partial copy.
- **Secrets are not newly exposed to the worker.** A worker already reads these
  files in the parent's checkout through the same workspace policy. What widens is
  *where they rest*: a copy lives in the worktree until it is removed, and a worktree
  kept for a conflict or a failed worker keeps its copies. The guide says so and
  tells the operator what to remove.
- **Operator switch.** `subagents.worktree_bootstrap` (default `true`) turns both
  mechanisms off and restores the bare checkout. It is an operator setting, never a
  model argument, like `subagents.isolation`.
- **Copies never come back.** They remain git-ignored in the worktree, so harvest
  (`git add -A`) skips them and the patch applied to the parent cannot contain them.

### What setup changed is not the worker's work

Setup may create files git does not ignore. If left alone, harvest would report
them as the worker's changes and `git apply` would write them into the parent.
After setup, the pool commits the worktree (`WorktreeManager.commit_all`) and uses
that commit as the worktree's base for `changed_files` and `diff_patch`. The
worker's evidence (`changed_paths`, `completion_evidence`) therefore holds only what
the worker did.

## Design

- `worktrees/manager.py`: `WorktreeManager.ignored_files(pathspecs)`.
- `subagents/bootstrap.py` (new, stdlib only, `Any`-free): `read_include_patterns`,
  `select_included`, `copy_included`, `plan_bootstrap`, `run_worktree_setup`,
  `BootstrapError`, `BootstrapPlan`, `IncludeSelection`. The environment module is
  imported lazily, so a session that never isolates pays nothing.
- `subagents/isolation.py`: `PoolIsolation(…, bootstrap=True, trust_store=None)`;
  `prepare` plans once per pool (a bad project file fails before any worktree
  exists), copies into each worktree, runs setup in all worktrees concurrently
  (one `threading.Event` cancels every command), commits the result as the base,
  and returns `WorkerWorkspace(included=…, setup_ran=…, base_commit=…)`.
  `PoolIsolation.notes` carries what the parent should be told. Cancellation of
  `prepare` removes the worktrees it made (it previously left them).
- `subagents/pool.py`: passes `subagent_settings.worktree_bootstrap`; appends
  `PoolIsolation.notes` to the digest's `=== Note ===` section. A retry
  (SUBAGENT-24) goes through the same `prepare`, so it is prepared identically.
- `config.py`: `SubagentSettings.worktree_bootstrap`, parsed, validated (a boolean)
  and shown by `config show`.

No kernel state, event, journal or persistence format changes.

## Acceptance criteria

| ID | Criterion | Evidence |
|---|---|---|
| A1 | A listed, ignored file reaches every worktree with its owner permission bits; an ignored file that is not listed does not. | `test_listed_ignored_files_are_copied_and_unlisted_ones_are_not` |
| A2 | A copy is never harvested or applied back, and the parent's file is untouched by a worker's edit. | `test_a_copied_file_is_never_harvested_or_applied_back` |
| A3 | A tracked or unmatched entry copies nothing; a listed symlink is skipped, not followed. | `test_a_file_that_is_listed_but_not_ignored_is_left_to_git`, `test_a_listed_symlink_is_skipped_not_followed` |
| A4 | Each unsafe pattern form refuses the pool with the line number and leaves no worktree. | `test_a_pattern_that_could_leave_the_repository_refuses_the_pool` |
| A5 | A list over the file-count or file-size limit is an error, not a partial copy. | `test_a_list_that_matches_too_much_is_refused_not_copied_partially` |
| A6 | `worktree_bootstrap = false` gives a bare checkout and does not read the list; the setting is validated and loaded from TOML. | `test_bootstrap_off_leaves_a_bare_worktree_and_ignores_the_list`, `test_worktree_bootstrap_off_gives_a_worker_a_bare_checkout`, `test_the_bootstrap_setting_is_validated_and_loaded` |
| A7 | A trusted manifest's setup runs in every worktree, sandboxed, and its output is the base, not the worker's change; nothing it made reaches the parent. | `test_trusted_setup_runs_in_every_worktree_and_is_not_the_workers_work` |
| A8 | An untrusted, or edited-after-trust, manifest is not run; workers stay isolated; the digest says so. | `test_an_untrusted_manifest_is_not_run_and_the_parent_is_told`, `test_a_manifest_edited_after_it_was_trusted_is_untrusted_again`, `test_an_untrusted_environment_manifest_is_reported_in_the_digest` |
| A9 | A failing step, missing Bubblewrap, or an invalid manifest refuses the worktrees with a named reason and leaves nothing behind. | `test_a_failing_setup_refuses_the_pool_and_leaves_nothing_behind`, `test_setup_fails_closed_without_bubblewrap`, `test_an_invalid_manifest_is_reported_not_ignored` |
| A10 | A project that git-ignores `.agenthicc/` still gets setup, from the reviewed copy. | `test_a_manifest_the_project_git_ignores_is_still_run_from_the_reviewed_copy` |
| A11 | Setup sees the copied files; cancelling `prepare` stops the commands and removes the worktrees. | `test_setup_sees_the_copied_files_and_cancelling_prepare_removes_the_worktrees` |
| A12 | A real worker in a pool reads the copied file; a retry's worktree is prepared the same way. | `test_a_worker_in_a_worktree_can_use_a_listed_git_ignored_file`, `test_a_retry_worktree_is_prepared_from_the_project_like_the_first_attempt` |

## Out of scope

- Copying directories wholesale or symlinking them to the parent's. A symlink back
  into the parent is a write path past the isolation, which SUBAGENT-15 exists to
  close.
- Gitignore-style unanchored patterns (`.env` matching at any depth) and negation.
  Patterns are git glob pathspecs from the repository root; use `**/.env`.
- Per-type or per-task setup, and running a setup step on a retry only when the
  first attempt skipped it. The manifest is project-wide.
- Prompting the operator to trust a manifest during a pool. Trust stays an explicit
  `agenthicc worktrees trust` decision made outside a model turn.
- Running a setup step in a worktree that is *not* a pool worktree (workflow
  workers requiring a worktree do use `prepare`, so they receive it).

## Documentation

`docs/guides/subagents.md` (new section), `docs/guides/configuration.md`,
`docs/guides/worktree-environments.md`, `architecture/08-subagents-and-worktrees.md`,
`llms-full.txt` (`SubagentSettings`).
