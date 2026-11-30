# CLAUDE.md — Development guide for agenthicc

This file is a concise maintainer guide. The user-facing project description is
in [README.md](README.md); how the components fit together is in
[architecture/](architecture/README.md); the prioritized improvement backlog is
[`PRD-138`](prds/prd-138-repository-improvement-roadmap.md). How an AI agent
should work here (subagents, scope of authority, reporting) is in
[AGENTS.md](AGENTS.md).

> **Delivery rule for every agent and every change.** Work on your own git
> branch in your own git worktree, never in the shared checkout. Finish by
> opening a pull request to `main` with `gh`, watch its CI until the
> **Required checks** job is green, and stop there. **Never merge** a pull
> request unless the user explicitly tells you to. The steps are in
> [Delivery workflow](#delivery-workflow-branch-worktree-pull-request).

## Project model

agenthicc is a Python 3.11+ agent runtime built around lauren-ai. The current
interactive path is:

```text
CLI → session context → reactive TUI workspace
                    ↘ workflow runner → agent turn → tools
                                      ↘ kernel EventProcessor → reducer → log
```

There are two intentionally different state containers:

- `agenthicc.kernel.state.AppState` is frozen domain state. It changes only by
  applying events through `root_reducer` and is the durable/auditable model.
- `agenthicc.tui.conversation_store.AppState` is mutable reactive presentation
  state. It owns input, overlays, conversation rendering, metrics, mode display,
  approvals, and workflow progress.

Do not import one as a replacement for the other. When a feature crosses the
boundary, document and test the bridge in `runners/tui_session.py` or the
relevant runner context.

The repository does not currently contain `agenthicc.api`, `tui.app`, or the
old `tui.transcript` module. `tools/hooks.py` and `tools/executor.py` are
present compatibility adapters over lauren-ai's canonical hook and executor
contracts; they are not a separate lifecycle runtime. Do not add code or docs
against the absent API or historical TUI paths without first resolving the
product decision in PRD-138.

## Environment

```bash
export ANTHROPIC_API_KEY="sk-ant-..."  # default provider
export OPENAI_API_KEY="sk-..."         # with execution.provider = "openai"
# Ollama requires no key; configure execution.provider = "ollama"
```

The default model is resolved by `config.PROVIDER_DEFAULT_MODELS`; do not copy
a model name into documentation without checking that mapping first.

## Useful commands

```bash
uv sync --extra dev

uv run ruff check src/ tests/ scripts/
uv run ruff format --check src/ tests/ scripts/
uv run mypy src/agenthicc
uv run python scripts/type_audit.py --check docs/reference/type-safety-baseline.json
uv run pytest tests/unit -q
uv run pytest tests/integration -q
uv run pytest tests/e2e -q
uv run pytest tests/ -q

uv run agenthicc                 # Rich TUI
uv run agenthicc --headless     # stdin → JSON-lines
uv run agenthicc config show
uv run agenthicc sessions list
```

Linux development and CI environments need the `bubblewrap` (`bwrap`) OS
package for worktree-environment command execution and its isolation tests.
These commands fail closed when Bubblewrap is unavailable rather than falling
back to an unrestricted shell.

The developer virtualenv normally also carries the optional `book`,
`playwright` and `cloakbrowser` extras (the `dev` extra already pulls `book`).
`uv sync --extra dev` is an *exact* sync: it silently uninstalls any extra it
does not name, which breaks the book, screenshot and browser tests. Sync with
`uv sync --extra dev --extra book --extra playwright --extra cloakbrowser --inexact`
(or `uv pip install` the one package you need). `uv run` syncs inexactly and
is safe, and nox sessions build their own virtualenvs, so neither is affected.

The host can be heavily loaded. Timing-sensitive tests (subprocess timeouts,
`tests/performance`, cassette replays, worker status waits) can fail only
under load or under branch-and-subprocess coverage: check `uptime` and re-run
the failure in isolation before treating it as a regression, and say that you
did. A full `nox -s coverage` takes about an hour; run it in the background,
leave the tree alone while it runs, and re-run it in full after the last fix
before claiming green.

`noxfile.py` defines the CI sessions and embeds the `llms-full.txt` symbol
check. Every session runs on nox's uv backend and installs the project and its
one declared `dev` extra into the session's own virtualenv: TUI and API modules
are base-package code with no separate extras, and the documentation and
release toolchain (MkDocs, MkDocs Material, pymdown-extensions, twine) is part
of `dev`. Enumerate them with `uv run nox --list`: `tests`, `tests_unit` and
`tests_integration` (each on 3.11, 3.12 and 3.13), `tests_e2e`,
`tests_windows`, `workflow_recovery`, `coverage`, `lint`, `format`, `typecheck`,
`typecheck_contracts`, `type_audit`, `docs`, `build`, `build_check`,
`llms_check`, and `clean`.

The integration matrix exercises workflow scenarios S2, S4, and S9 across
the three supported Python versions.
`uv run nox -s workflow_recovery` runs the required checkpoint compatibility
gate, including resumed execution from a pre-stack checkpoint.

`.github/workflows/ci.yml` runs every gate and ends in one aggregate
**Required checks** job, the single status to watch and to see green before
anyone merges. CI runs on pull requests to `main`/`dev` and on pushes to those
two branches only, not on feature-branch pushes, so the local hooks gate your
commits and pushes, and the pull request's CI is the check you watch (see
[Delivery workflow](#delivery-workflow-branch-worktree-pull-request)).
The owner has decided `main` stays unprotected (PRD-250 WS-1.3 was dropped): CI
plus the local hooks are the gates. GitHub will therefore not stop a merge, so
the no-merge rule below is enforced by you, and you must not run
`scripts/apply_branch_protection.sh` or change repository settings unless
asked. The release workflow re-runs that CI for the tagged commit. Quality baselines (the type-safety baseline, the
coverage floor, the gate definitions) are owned in `.github/CODEOWNERS`, and
the type ratchet fails when a pull request raises a baseline value.

## Delivery workflow: branch, worktree, pull request

Every agent that changes this repository (code, tests, docs or PRDs) follows
this workflow. The checkouts are shared, and a half-finished edit in one tree
fails every other agent's tests, type checks and push hooks, so no one works in
the primary checkout.

1. **Branch and worktree first.** Never edit, commit or switch branches in the
   primary checkout or in another agent's worktree. Create your own branch off
   current `origin/main` in its own worktree, named for the work with a
   conventional prefix (`feat/`, `fix/`, `docs/`, `refactor/`, `test/`):

   ```bash
   git fetch origin
   git worktree add ../agenthicc-wt/<topic> -b <type>/<topic> origin/main
   cd ../agenthicc-wt/<topic>
   ```

   The worktree has its own virtualenv; sync it as described under
   [Useful commands](#useful-commands) before running a gate.
2. **Verify where you work.** Run the gate for each surface you changed (see
   [Surfaces and gates](#surfaces-and-gates)) and commit explicit paths.
3. **Push the feature branch to the remote, then open a pull request.** Pushing
   is a must, not an option: unpushed commits live only in one worktree and are
   lost when it is removed, and CI cannot run on them. Push right after your
   first commit and again after every fix, and never end a task with commits
   that are not on `origin`. The push hook takes about ten minutes, so run the
   push in the background. Then open the PR against `main`:

   ```bash
   git push -u origin <type>/<topic>
   gh pr create --base main --title "<conventional subject>" --body-file <file>
   ```

   The body says what changed and why, which gates you ran with their results,
   and what you did not run. Never push to `main`, never force-push, and never
   push to a branch you did not create.
4. **Watch CI to the end.** Follow it with `gh pr checks <number> --watch`; the
   aggregate **Required checks** job is the verdict, and the coverage job alone
   takes about twenty minutes. When a job fails, read it with
   `gh run view <run-id> --log-failed`, fix on the same branch, push, and watch
   again. A timing-sensitive failure that passes in isolation may be re-run
   with `gh run rerun <run-id> --failed`; say that you did. A pull request is
   not ready while a required job is failing or pending, or when its result
   belongs to an older commit than the branch head.
5. **Never merge.** Do not run `gh pr merge` (that includes `--auto` and
   `--admin`), do not merge through the web UI or the API, and do not push to
   `main`. Merge only when the user, in the current conversation, tells you to
   merge that pull request; use a merge commit (`gh pr merge <number> --merge`).
   Approval of the plan or the code is not an instruction to merge.
6. **Report and stop.** Give the pull request URL, the result of each CI job,
   and what remains unverified, and confirm with `git status -sb` that your
   branch is level with `origin`. Leave the branch and worktree in place until
   the pull request is merged or closed; remove them with `git worktree remove`
   afterwards.

Subagents each get their own worktree off your branch (see "Changing
subagents"); only you push and open the pull request. Read-only work (answering
questions, investigating, reviewing) needs no branch. Only an explicit
instruction from the user to merge overrides step 5.

## Optional workflow: proposals as issues

Not the default. When a study or review yields several independent proposals
for the owner to choose among, an agent may publish each as a GitHub issue
instead of building anything:

- One issue per proposal, titled `[<PRD id> <proposal id>] <what it does>`,
  with the gap, the evidence, the proposed change, size and risks, and a link to
  the PRD at a commit. The PRD lists the issue numbers.
- The owner decides by label: `should-implement` (green) or
  `should-NOT-implement` (red). Agents never apply either label.
- Only an issue labelled `should-implement` is built, starting with its own PRD
  and then the delivery workflow above. One labelled `should-NOT-implement` is
  closed business.
- Open issues only when the user asked for them. The steps are in
  [AGENTS.md](AGENTS.md#proposing-work-as-issues-for-the-owner-to-decide-optional).

## Commits, hooks and pushing

- `uvx pre-commit install` wires two stages. **Commit** runs file hygiene,
  `ruff check` and `ruff format --check`. **Push** runs `mypy src/agenthicc`,
  the type-audit ratchet and the whole `tests/unit -q -x` suite on the working
  tree — about ten minutes, longer than a typical foreground tool timeout. Run
  `git push` in the background and wait for it to finish.
- Leave the working tree alone while a push runs. The hooks stash unstaged
  files and restore them afterwards; an edit during the run fails it with
  "files were modified by this hook". Move unfinished files that would fail
  mypy or the tests out of the tree first, or push from a clean linked
  worktree, which the delivery workflow already gives you
  (`tests/conftest.py` strips `GIT_DIR`, `GIT_INDEX_FILE` and
  related variables so a hook-driven push cannot point git tests at the real
  repository). If `git status` ever says "must be run in a work tree", run
  `git config --local core.bare false` and look for a stray test
  `user.name`/`user.email`.
- Never `--no-verify`, and never weaken a hook or a gate to get a commit
  through.
- Keep other people's uncommitted work out of your commits: read
  `git status --short` first and stage explicit paths. When a shared file such
  as `prds/README.md` carries someone else's hunk, build the staged blob from
  `git show HEAD:<file>` plus your own change (`git hash-object -w`, then
  `git update-index --cacheinfo`).
- If `git config user.name`/`user.email` are empty, set `GIT_AUTHOR_NAME`,
  `GIT_AUTHOR_EMAIL`, `GIT_COMMITTER_NAME` and `GIT_COMMITTER_EMAIL` in the
  environment of the commit command; do not edit git config.
- Commit in the repository's conventional style (`feat(scope): …`, with `!`
  for a breaking change): one commit per completed PRD, or per coherent slice.
  Pull requests are merged with merge commits, and only when the user says to
  merge.
- Push only your own feature branch, as the delivery workflow describes. Do not
  change GitHub settings, branch protection included, unless the task asks for
  it.

## Surfaces and gates

| Surface | Paths | Gate |
|---|---|---|
| Documentation | `docs/`, `architecture/`, `README.md`, `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING.md`, `skills/`, `llms.txt`, `llms-full.txt` | `uv run mkdocs build --strict`; `uv run nox -s llms_check` when public symbols change |
| Source | `src/`, `tests/`, `scripts/`, `noxfile.py`, `pyproject.toml`, `.github/`, `mkdocs.yml` | `uv run nox -s lint`, `-s typecheck`, `-s type_audit`, and the unit/integration/E2E sessions |

A documentation-only change needs the documentation gate and nothing else.
`README.md` and `architecture/` are outside `docs/`, so `mkdocs build --strict`
never reads them and their links must be checked separately. `mkdocs.yml` is site configuration: a nav
edit is a source-surface change. `prds/` and `CHANGELOG.md` are historical and
user-visible records, not current API documentation.

## Ownership map

| Area | Canonical files | Responsibility |
|---|---|---|
| Package entry point | `src/agenthicc/__main__.py`, `src/agenthicc/cli/` | CLI parsing, command discovery, dispatch |
| Kernel state | `kernel/state.py` | Frozen domain dataclasses and copy-on-write helpers |
| Repository schedules | `schedules/` | Durable user-local schedule revisions, recurrence, receipts, and single-owner scheduler dispatch |
| Kernel events | `kernel/events.py` | Event/effect serialization and event contract |
| Kernel reduction | `kernel/reducer.py` | Pure handlers and `_HANDLERS` registry |
| Kernel runtime | `kernel/processor.py` | Queue, run loop, persistence, subscribers, effects |
| Configuration | `config.py`, `security.py` | TOML/env/CLI merge and security policy translation |
| Session orchestration | `runners/session_context.py`, `runners/tui_session.py`, `runners/headless.py` | Runtime construction, turn routing, shutdown |
| Workflows | `workflows/` | Phase specs, runners, registry, built-in code-plan workflow |
| Agents | `agents/` | Built-in and filesystem-discovered agent definitions |
| Subagents | `subagents/policy.py`, `subagents/communication.py`, `subagents/pool.py` | Effective policy snapshots and bounded parent/peer worker communication |
| Tools | `tools/`, `agent_tools.py` | Tool contracts, capabilities, approvals, MCP, FS/git/exec integrations |
| Security | `tools/sandbox.py`, `tools/capability_gate.py`, `security.py`, `plugins/trust.py` | Paths, network, capabilities, trust |
| Memory | `memory/`, `tools/fs/file_cache.py` | Tiers, journal, compaction, semantic index, durable file cache |
| Reactive TUI | `tui/conversation_store.py`, `tui/workspace/`, `tui/input/` | Signals, rendering, overlays, input capabilities |
| Terminal | `tui/terminal/`, `tui/cbreak_reader.py` | Platform-specific raw mode and key decoding |
| Runtime commands | `commands/`, `tui/runtime/commands.py`, `tui/triggers/` | Slash commands, command bus, trigger picker |
| Extension loading | `plugins/`, `skills/`, `modes/`, `commands/plugin_loader.py` | Discovery, validation, trust, precedence |
| Test fixtures | `tests/conftest.py`, `tests/conftest_cassette.py` | Shared state, processor, cassette fixtures |
| Public LLM docs | `llms.txt`, `llms-full.txt` | AI-consumed package/API documentation |

## Change patterns

### Adding an event

1. Define the payload contract in `kernel/events.py` or its docstring.
2. Add a pure handler in `kernel/reducer.py` and register it in `_HANDLERS`.
3. Add a reducer unit test and, when relevant, processor/effect coverage.
4. Update `llms-full.txt` if the event or symbol is public.
5. Update the architecture/storage docs if the event changes persistence or UI.

### Adding a workflow phase or workflow

1. Use `PhaseSpec` and `WorkflowPlugin` in `workflows/plugin.py`.
2. Register through the workflow registry/loader; do not create a second
   discovery convention.
3. Test transitions, retries, rejection loops, parallel phases, and resume.
4. Pass the complete `WorkflowConfig`/turn context, including memory and
   semantic index dependencies when the phase needs them.
5. Reconcile declarative phase metadata with runtime behaviour; an inert
   configuration field is a bug even if the happy path works.

### Changing scheduled workflows

Schedule mutation belongs in `schedules/manager.py` and durable state belongs
in `schedules/store.py`. Preserve the explicit service lease, due-cursor CAS,
unique occurrence key, revision snapshot, deterministic session identity, and
cross-process dispatch lock. An edited schedule must stay paused until its new
next-run timestamp is reviewed and confirmed. Validate changes against the
registered workflow, saved provider profile, and Safe/Plan/Yolo ceiling. See
`docs/guides/scheduled-workflows.md` for DST, downtime, and operator semantics.

### Adding a tool

1. Prefer the existing lauren-ai tool decorator and capability metadata when
   the tool is a callable; use `Tool` for a class-based integration.
2. Return structured, JSON-serializable results and classify errors.
3. Use `WorkspaceView` for filesystem paths and the shared HTTP client for
   network calls. Never instantiate a private `httpx.AsyncClient` in a tool.
4. Add capability, approval, timeout, failure, and output-bound tests.
5. For project/user plugins, document trust and dependency requirements.

### Adding a slash command

1. Register it in `commands/builtins.py` or through the supported command
   plugin loader so the trigger picker can see it.
2. Provide a handler, or explicitly intercept it in `TUISession` when it needs
   session-local state (as `/workflow` and `/compact` currently do).
3. Keep completion, dispatch, aliases, argument hints, and help output in one
   registry. The legacy names in `tui/input/completions.py` are compatibility
   adapters over that canonical registry.
4. Test both picker visibility and execution.

### Changing subagents

Subagents exist to hasten work by parallelising it, and they must behave like
the main agent. See SUBAGENT-12 to SUBAGENT-15.

1. All built-in subagent roles inherit the parent turn's delegable tools.
   Mode, phase, skill, and explicit type and depth restrictions apply. The
   existing runtime owns session controls and binds nested spawns to workers.
2. No hidden corrective "nudge" turn and no retry that papers over a weak
   worker. A worker that only narrates fails at once with `missing_mutation`
   or `missing_action`.
3. Success is runtime-observed evidence (`completion_evidence`), never the
   model's prose; report what the runtime saw.
4. Parallel file-changing workers each get their own git worktree, started
   from a snapshot of the parent's uncommitted state and applied back with
   `git apply`. Two writers in one directory silently lose a change.
5. Test the failure path with a named reason, not only the happy path.

### Extending the TUI or terminal

- Presentation state belongs in `tui/conversation_store.py`.
- Long-lived rendering belongs in `tui/workspace/`.
- Input behaviour belongs in `tui/input/` capability handlers.
- `get_backend()` is the only terminal-platform selection point.
- POSIX calls stay in `posix_backend.py`; Windows console calls stay in
  `windows_backend.py`; `Key` remains canonical in `cbreak_reader.py`.
- Test non-TTY startup, resize, Unicode/color fallback, paste, Ctrl+C, and
  Shift+Tab on the relevant backend.

## Invariants

- `root_reducer` is pure: no I/O, awaiting, mutation, or global state.
- Kernel `AppState` is frozen; use events and `with_*` helpers.
- Start `EventProcessor.run()` before emitting and await `drain()` before
  asserting state.
- A session owns and closes its processor, workspace, journal, cache, MCP
  registry, and background tasks.
- File access must stay inside `WorkspaceView`; network access must pass the
  configured allow-list.
- Child agent capability scopes may only restrict their parent.
- Tool results and conversation transitions must remain serializable and
  replay-safe.
- New or modified Python signatures use concrete parameterized types; do not
  introduce `Any` when a real type is knowable. In a new file `Any` appears
  zero times: import real types under `TYPE_CHECKING`, write `X | None`,
  `list[T]` and `dict[str, T]`, use frozen dataclasses or `TypedDict` for
  payloads, name structural types with aliases, and fall back to `object` only
  as a last resort. When a type truly cannot be expressed (for example private
  lauren-ai internals reached through `getattr`), say why in a comment instead
  of silently falling back to `Any`.
- Public symbols exported by `__all__` need a `### Symbol` entry in
  `llms-full.txt` until the checker is replaced by a generated reference.
- Replace, don't layer. The project is not in production. When a change
  supersedes a symbol, delete it and fix every caller and test in the same
  change: no compatibility shims, aliases, dual paths, `Optional` escape
  hatches, fakes of the old object, or `isinstance` branches and
  `# type: ignore` comments that only supported the old path. Prove it with
  `grep -rn "<OldSymbol>" src/ tests/ docs/` returning nothing.
- Study before fixing. Read every file in the call chain, from the failing
  site back to the entry point, and the contract between the components
  involved, before writing the change. A fix written from an error message and
  one crashing line produces the next bug.

## Test placement

| Test type | Location | Use |
|---|---|---|
| Unit | `tests/unit/` | Pure reducers, parsers, registries, configuration, rendering, security |
| Integration | `tests/integration/` | Real processor, memory/database, plugin/tool/workflow boundaries |
| E2E | `tests/e2e/` | Full session, cassettes, TUI/runtime and cross-component behaviour |
| Performance | `tests/performance/` | The reconstruct-site performance case |
| Fixtures | `tests/fixtures/` | Shared non-test data used by the suites above |

`tests/conftest.py` and `tests/conftest_cassette.py` hold the shared state,
processor, and cassette fixtures. `pyproject.toml` sets `asyncio_mode = "auto"`,
`testpaths = ["tests"]`, `timeout = 60`, and the `unit`, `integration`, `e2e`,
`cloakbrowser`, and `playwright` markers. The Nox sessions that drive these
directories are `tests_unit`, `tests_integration`, `tests_e2e`, and `coverage`.

Use the shared fixtures and mark tests with the configured `unit`,
`integration`, or `e2e` marker where appropriate.

## Documentation rule

When behaviour changes, update the relevant guide and the LLM documentation in
the same change. If a module is removed or renamed, search the whole repository
for its old path before declaring the migration complete. Keep historical PRDs
as history, but label them so they cannot be mistaken for current API docs.
