---
title: "PRD-270: A Finished Background Terminal Reaches the Foreground Agent, and the Agent Is Told It Will"
status: Implemented
version: 1.0.0
created: 2026-11-29
scope: "the completion contract of an owned background terminal: what its receipt tells the model, which turns carry its completion notice, and the proof that a terminal backgrounded by the agent or by the user is announced without the agent waiting"
related_prds:
  - COMM-01 # Ctrl+B moves a foreground command to the background
  - COMM-02 # Tell the agent when a background terminal finishes (the notice this PRD completes)
  - PRD-149 # Owned background terminals
  - SUBAGENT-19 # Durable notices and the idle wake this notice travels on
tags:
  - terminals
  - notices
  - workflows
  - tools
---

# PRD-270 — A finished background terminal reaches the foreground agent, and the agent is told it will

## 1. Summary

A command can end up in the background two ways: the agent starts it with
`background: true`, or the user presses Ctrl+B while the agent waits on it. In
both cases the agent should carry on, and be told when the command ends. It
should not have to call `wait_terminal` to find out.

COMM-02 already built the notice. This PRD does not build it again. It closes
the three gaps that still make the agent wait, each one measured on a real
session (section 3):

1. **The model is never told a notice will come.** The `background: true`
   receipt says nothing about it, and the Ctrl+B receipt tells the model to
   "Use wait_terminal". A model that is told to wait, waits.
2. **A workflow phase never receives the notice.** The phase's notice source
   leaves terminals out, so a phase agent that backgrounds a build is not told
   at any tool boundary.
3. **Nothing proves the path end to end.** COMM-02's wake test replaces the wake
   with a stub, so a regression in the real path would pass.

## 2. Goals and non-goals

Goals:

- G1. The receipt of every backgrounded command says, truthfully for the turn
  that receives it, whether a completion notice will arrive.
- G2. Where a notice will arrive, the receipt tells the model not to wait or
  poll, in the words the subagent pool receipt already uses.
- G3. A workflow phase turn receives terminal notices at its tool boundaries.
- G4. Real-session tests cover both origins (agent, user) at both delivery
  points (tool boundary, idle wake), and the workflow phase.

Non-goals:

- N1. Changing the notice text, its untrusted-output framing, the cap of eight
  per boundary, or the wake conditions. COMM-02 owns them.
- N2. Removing `wait_terminal`. It stays for the case where the agent cannot
  proceed without the result.
- N3. Headless runs and background workers (section 7). They have no session
  that outlives the turn, so a notice cannot be promised there. Their receipt
  says so.

  > **Superseded for background workers by
  > [COMM-06](agent-comms-nov/COMM-06-idle-worker-wakes-on-terminal-completion.md).**
  > A background worker now stays alive, idle, for the one-shot terminals its agent
  > started and wakes the agent when one ends, so its receipt promises the notice
  > (unless `[background] terminal_hold_enabled = false`). N3 still holds for
  > `--headless` runs.

## 3. Current state (measured 2026-11-29, `origin/main` at `c7eec41`)

The measurements used the real `TUISession` harness in
`tests/subagent_sessions.py`, real subprocesses and a scripted model, and
recorded every request the model was sent.

| # | Scenario | Result |
|---|---|---|
| M1 | Direct turn. Agent starts a command with `background: true`, then runs another tool. | Notice delivered after that tool's result. Works. |
| M2 | Direct turn. Agent starts a background command and ends its turn. | The idle session is woken with the notice. Works. |
| M3 | Direct turn. User moves a foreground command with Ctrl+B; the agent ends its turn. | The idle session is woken with the notice. Works. |
| M4 | The `background: true` receipt. | `{"ok", "background", "terminal_id", "state", "pid", "label", "tool_call_id", "lifecycle"}`. No word about a notice. |
| M5 | The Ctrl+B receipt. | Its `message` ends "Use wait_terminal, inspect_terminal or stop_terminal with that terminal_id." |
| M6 | Workflow phase turn. Agent starts a fast background command, then runs two more tools and completes the phase. | No notice at either tool boundary. The terminal was still unannounced 1.5 s after the turn ended. |

Why, by reading the code:

- M4 and M5: `TerminalManager.start` and `TerminalManager.adopt`
  (`background/terminals.py`) build the receipts. `wait_terminal`'s description
  is "Wait for an owned background terminal handle" (`tools/exec/agent_tools.py`).
  No prompt mentions the notice. The subagent pool receipt, by contrast, says
  "Your turn is not blocked … You will be resumed automatically … Do not poll"
  (`subagents/spawn_mode.py`, `background_receipt_text`).
- M6: `JournalNoticeSource.claim` adds terminals only `if self.phase_owner is
  None`, and `PhaseSubagentHost.run` builds the phase source without a terminal
  manager (`runners/workflow_phase_subagents.py`). A unit test pins this:
  `test_a_workflow_phase_source_does_not_carry_session_terminals`.
- Proof gap: `test_the_session_wakes_once_when_a_terminal_ends_and_delivers_it`
  replaces `_hint_subagent_activity` with a list append, so the wake turn never
  runs in a test.

## 4. Design

### 4.1 One question, asked at the tool call: will this turn be told?

A notice reaches a turn only if the turn's bound notice source reads the
terminal manager that owns the command. That is a fact about the calling turn,
not about the manager: the main agent's turn has such a source, a subagent
worker's turn has none (`bind_turn_notices(None)` in `subagents/pool.py`), and a
headless turn has none.

- `NoticeSource` gains `announces_terminals(manager) -> bool`.
  `JournalNoticeSource` answers `self.terminals is manager`.
- `runners/agent_turn_context.py` gains `turn_announces_terminals(manager)`,
  which asks the bound source. It ignores the momentary delivery guard: the
  guard defers a notice, it does not cancel it.
- The exec tools' context builder (`_CTX`) puts the answer in the tool context
  as `terminal_notices`. A tool run without that key gets `False`.

### 4.2 The receipt states the contract

`background/terminals.py` gains `completion_guidance(terminal_id, lifecycle,
notified)`, the only place the wording lives. `start` and `adopt` take
`notified: bool` and put the guidance in the receipt's `message`. The receipt
also carries `completion_notice: bool`, so a caller can read the contract without
parsing a sentence.

| Case | Guidance |
|---|---|
| Notified, one-shot | Your turn is not blocked. You will be notified automatically when it finishes, with its outcome and the tail of its output. Do not call `wait_terminal`, sleep or poll to wait for it, and do not run the command again. |
| Notified, service | It keeps running. You will be notified automatically if it exits. Do not wait for it to finish. |
| Not notified | No completion notice is delivered in this context. Call `wait_terminal` when you need the result. |

The Ctrl+B receipt keeps its first sentence ("The user moved this command to the
background; it is still running as …") and replaces the "Use wait_terminal …"
sentence with the guidance.

`wait_terminal`'s description becomes: block until a terminal finishes; usually
unnecessary, because a finished terminal is announced automatically when its
receipt said so.

### 4.3 A workflow phase carries terminal notices

- `JournalNoticeSource.claim` includes terminals whenever it has a manager,
  whatever its scope.
- `PhaseSubagentHost.run` passes the session source's manager to the phase
  source.

Two sources can now read one manager. That is safe: a claim and its delivery run
synchronously on one event loop, delivery records the notice's message id in the
journal and marks the terminal observed, and both sources check both.

## 5. Functional requirements

- FR-1. A `background: true` receipt and a Ctrl+B receipt each carry
  `completion_notice` and a `message` with the guidance of section 4.2.
- FR-2. `completion_notice` is true exactly when the calling turn's notice
  source announces the owning manager's terminals.
- FR-3. A refused or failed start carries no guidance: there is no terminal.
- FR-4. A workflow phase turn that has a phase notice source receives a finished
  terminal's notice at its next tool boundary, once.
- FR-5. A terminal announced to a phase turn is not announced again to the
  session, and the reverse.
- FR-6. A subagent worker's receipt says no notice is delivered.

## 6. Acceptance criteria

1. Direct turn, `background: true`: the receipt has `completion_notice: true`
   and tells the model not to wait; the notice follows the next tool result.
2. Direct turn, the agent ends its turn: a wake turn runs and its request holds
   the notice. The real wake runs; nothing is stubbed.
3. Direct turn, Ctrl+B: the receipt has `completion_notice: true`, does not
   contain "Use wait_terminal", and the notice wakes the idle session.
4. Workflow phase: the notice arrives at the phase's next tool boundary, and the
   session source has nothing left to claim.
5. A tool context without a notice source (a worker, headless) yields
   `completion_notice: false` and names `wait_terminal`.
6. A service's guidance says it is notified on exit, not on completion.
7. In no scenario does the scripted model call `wait_terminal`, and the notice
   still arrives.

## 7. Limitations, stated on purpose

- **Headless runs and background workers.** *(Background workers: superseded by
  [COMM-06](agent-comms-nov/COMM-06-idle-worker-wakes-on-terminal-completion.md),
  which makes the decision this paragraph leaves open: the worker holds open for
  its one-shot terminals, bounded by `terminal_hold_max_s`,
  `terminal_hold_max_wakes` and its wall timeout, and never for a service.
  The text below is what 1.0.0 shipped, and is still true of `--headless`.)* They bind no notice source for a
  turn, and `_close_headless_session` stops every terminal when the run ends. A
  notice there could only arrive at the next run, after the terminal was
  stopped. The receipt therefore says no notice is delivered, and the agent
  waits when it needs the result. Promising otherwise would need the runner to
  hold the process open for unfinished terminals, which is a separate decision
  (how long, and what of a command that never ends).
- **A workflow turn that runs without the phase host** (no checkpoint support,
  shared parallel memory, or a memory that is not the session journal) binds no
  source. Its receipt says no notice is delivered. The session still announces
  the terminal at its next direct turn or idle wake.
- **A subagent worker's terminal** lives in the session's manager, and its record
  does not name the worker. The session source announces it to the main agent,
  as it did before this PRD. Read, not measured; not changed here.
- **Delivery is at a boundary.** A notice does not interrupt a running tool or a
  streaming answer. It follows the next tool result, or wakes the session when
  the turn ends.

## 8. Test plan

- Unit (`tests/unit/test_terminal_completion_notices.py`): the guidance for each
  row of section 4.2; `announces_terminals`; the phase-scoped source now carries
  terminals (replacing the test that pinned the opposite); a notice claimed
  through one source is gone from the other.
- Unit (`tests/unit/test_background_terminals.py` or the exec tool tests): the
  receipts of `start` and `adopt` for `notified` true and false; a refused start
  has no guidance.
- Integration (`tests/integration/test_terminal_completion_contract.py`), real
  `TUISession`, real subprocess, scripted model: acceptance criteria 1 to 4 and
  7.
- Mutation checks, recorded in section 10: dropping the manager from the phase
  source, forcing `notified` false, and restoring the old Ctrl+B sentence each
  fail a named test.

## 9. Documentation

`docs/guides/command-execution.md` (the completion notice section and the Ctrl+B
steps), `llms-full.txt` for any public symbol added, and a line in COMM-02
pointing here.

## 10. Implementation record

Shipped as 1.0.0, as designed. No requirement was dropped or changed.

| Piece | Where |
|---|---|
| `completion_guidance`; `start(notified=…)`, `adopt(notified=…)`; `completion_notice` and `message` in both receipts | `background/terminals.py` |
| `NoticeSource.announces_terminals`; `JournalNoticeSource` carries terminals in every scope | `subagents/delivery.py` |
| `turn_announces_terminals` | `runners/agent_turn_context.py` |
| The phase source is given the session's manager | `runners/workflow_phase_subagents.py` |
| `terminal_notices` in the exec tool context; the `wait_terminal` description | `tools/exec/agent_tools.py`, `tools/exec/__init__.py` |

`notified` defaults to false on `start` and `adopt`. A caller that does not know
whether its turn is told gets the receipt that says to wait, which is the safe
error.

Tests:

- `tests/integration/test_terminal_completion_contract.py`: four real-session
  scenarios (tool boundary, idle wake, Ctrl+B, workflow phase). The model never
  calls `wait_terminal` in any of them. The idle wake is the real one.
- `tests/unit/test_terminal_completion_notices.py`: the guidance table, the
  receipts, `announces_terminals`, `turn_announces_terminals`, and the
  phase-scoped source, which replaces
  `test_a_workflow_phase_source_does_not_carry_session_terminals`.

Mutations, each caught by the named test:

| Mutation | Failing test |
|---|---|
| The phase host drops the manager | `test_a_workflow_phase_is_told_at_its_next_tool_boundary` |
| `claim` skips terminals for a phase scope | `test_a_workflow_phase_source_carries_session_terminals_and_announces_once` |
| The tool context never reports a notice | `test_the_notice_follows_the_next_tool_result_and_the_receipt_promised_it` |
| The Ctrl+B receipt says "Use wait_terminal" again | `test_a_command_the_user_moves_with_ctrl_b_is_announced_and_its_receipt_says_so` |
| `adopt` is not passed the turn's contract | the same test |
| The delivery guard cancels the promise | `test_a_turn_announces_terminals_only_through_its_bound_source` |
| A source claims every manager | `test_a_source_announces_only_the_manager_it_reads` |

Not verified: a live model's behaviour. The tests prove what the model is sent,
not that a given model then stops calling `wait_terminal`.
