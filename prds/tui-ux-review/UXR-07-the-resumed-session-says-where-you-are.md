---
title: "UXR-07: A resumed session says where you are"
status: Proposed
version: 1.0.0
date: 2026-11-30
scope: "what the operator sees after agenthicc --resume or --continue: the replay window and its boundary, oversized events, the notices about what was left out, the state of a saved workflow run, and the message when the session is already open elsewhere"
related_prds: [UXR-01, UXR-03, UXR-04, TUX-06, TUX-09, PRD-279, AGI-04]
tags: [tui, resume, replay, transcript, long-sessions]
---

# UXR-07: A resumed session says where you are

Priority P1. Evidence: 6 VERIFIED, 2 LEAD. The motivating session is the owner's
12-turn goal_flow session that was interrupted and then failed repeatedly; its
content is private and is not reproduced. Every example below comes from a
synthetic session built for this review and resumed with
`agenthicc --resume <id> --mode safe`.

## 1. Problem and evidence

Synthetic session: twelve user messages including a stopped goal_flow run (five failed
attempts), a 29 KB assistant answer, two tool calls and one denied tool call.
Resumed in a 110x30 tmux pane. (The same bookkeeping was seen resuming a copy
of the owner's session: a replay of tool rows and a notice under the status
line; nothing from it is quoted.)

### 1.1 The replay opens mid-turn, with no divider and no banner (VERIFIED)

The first row in the scrollback is the middle of a retry sequence:

```text
 · ⟳ clarify: attempt 5 of 5; complete_clarification() was not called
Working on step 1. Working on step 2. ...
 ✗ goal_flow stopped in phase 'clarify': ... Run 23123b2f is saved. ...
```

There is no `── replayed from ... ──` divider (`replay_boundary`,
`tui/workspace/appender.py:562`, `_render_replay_separator` `:1566`), no banner
(model, mode, directory) and no statement of how much history was left out.
The guide promises the divider (`docs/guides/tui.md`, "Resumed transcript").
The window is `DEFAULT_TRANSCRIPT_PREVIEW_EVENTS = 128` events
(`tui/runtime/session_log.py:34`), and those 128 include events that draw
nothing (`prompt_cache`, `turn_start`; in a real 12-turn session log they were
about a fifth of all records), so "20 turns" in the guide is not what the user gets.

### 1.2 A long answer is replaced by a marker (VERIFIED)

The 29 KB answer replays as one row:

```text
❯ <the prompt that produced it>
 · Transcript event (29271 bytes) omitted from preview; use /history and Enter to inspect.
```

`DEFAULT_TRANSCRIPT_EVENT_BYTES = 16 * 1024` (`session_log.py:36`). The marker
(`:841`) is the right defence for a megabyte of tool output and the wrong one for
the most useful row of a session, the long answer the operator came back to
read. The marker shows neither its first line nor its kind.

### 1.3 The notices are printed below the status line and point at keys that do not exist (VERIFIED)

After the replay, one line sits under the live status row:

```text
 ● Idle · opus-4.8 · ≈↑0 ↓1.4k                                          ? shortcuts
An oversized event is shown as a marker; inspect it with Enter.
```

and, resuming the owner's large session:
`Page scan reached its safety limit; press older to continue.` On the main
screen there is no `older` key and Enter on an empty prompt does nothing; the
actions exist only inside `/history` (`Ctrl+T`). The text comes from
`session_log.py:768-770`, written for the transcript view and shown unchanged
on a screen where it cannot be followed.

### 1.4 A saved, stopped run is invisible after resume (VERIFIED)

The replay shows `Run 23123b2f is saved. /workflow resume ...` as scrollback
text only. The status line carries no workflow segment, and `/workflow` with no
argument answers `No active workflow.` The way back into the run exists
(`/workflow resume`) and is discoverable only by reading the old row, which is
the one most likely to be outside the 128-event window.

### 1.5 `/workflow` with no argument is not a list (VERIFIED)

Before any run, `/workflow` printed `default · running`: the word `running` for
an idle session and no names. It does not list the workflows that can be run
(the `/` picker does) nor the runs that can be resumed. `_handle_workflow_command`
(`runners/tui_session.py:5151-5166`) prints only the stack.

### 1.6 The "already open" message is one line of internals (VERIFIED)

Resuming within seconds of closing a terminal (the owning process was still
shutting down) printed one line to stderr and exited:
`session '<id>' is already active (pid=1357519, host=<host>, entrypoint=hosted-tui; reason=live_owner)`
(`runners/session_lease.py:193`). It names a pid and a reason code but not the
two things the operator can do: wait a few seconds, or attach to the live
session (`agenthicc attach <id>`).

### 1.7 What the replay hides: tool-output noise (LEAD)

In the owner's session the replayed tool rows each show a truncated preview
that repeats the same warning line five times before `N more lines · ctrl+t to
expand`. The repeated lines use the preview's whole budget. Confirm with a
synthetic tool result of 200 identical lines: the preview should collapse
runs of identical lines into `line (x200)`.

### 1.8 The title and model of a replayed turn (LEAD)

The status line shows the configured model and a title derived at resume
(UXR-05 §1.4) while the replayed turns were produced by another model. Each
turn header does carry its model, so the information exists; confirm whether the
status line should say `resumed; next turn uses opus-4.8` when the two differ.

## 2. Goals

1. A resumed screen states what it is: the session, how much is shown, what is
   left out and how to reach it.
2. The most useful content (long answers) survives the preview in part.
3. A saved run is visible and resumable from the screen.
4. Refusals say what to do next.

## 3. Non-goals

- Changing the hard page limits that protect start-up time (`docs/guides/configuration.md`,
  resume transcript size); they stay.
- Changing the on-disk transcript format.

## 4. Product contract

Resume prints a session card, then the divider, then the window:

```text
  ◆ agenthicc 0.1.0 · resumed
    opus-4.8 · anthropic · Safe mode · <directory>
    Write a tiny hello module · 12 turns · last used 6:54 PM
    Saved run 23123b2f (goal_flow, stopped at Clarify) · /workflow resume
── 8 of 12 turns shown · /history for earlier ──────────────────────────────────
```

The window is counted in turns and visible rows, not raw events. An oversized
text event shows its first 40 rows and
`… 29 KB more · /history, Enter to read all`. Notices about the window are one
persistent notice above the composer, naming real keys (`Ctrl+T`, `/history`).
`/workflow` lists runnable workflows and saved runs. The conflict message reads:

```text
This session is open in another terminal (pid 1357519, started 6:41 PM).
Wait a few seconds if it is closing, or run: agenthicc attach <id>
```

## 5. Functional requirements

- FR-1. `print_welcome` takes `resumed: bool` and a `ResumeCard` (title, turn
  count, last-used time, saved run summary); the resume path prints it instead of
  nothing (`runners/tui_session.py`, `tui/welcome.py`).
- FR-2. `read_transcript_preview` selects by user turns first (default 20, as
  documented) and then by visible-row estimate, with events that render nothing
  excluded from the 128 budget; the hard byte limits are unchanged.
- FR-3. The divider is printed whenever at least one event is replayed and states
  `N of M turns shown`.
- FR-4. An oversized `text` event is truncated to its first 40 rows plus a
  `… N KB more` row, not replaced; other oversized kinds keep the marker
  (`session_log.py:841`).
- FR-5. Page notices become a persistent `Notice` above the composer using
  wording that names `Ctrl+T` and `/history`; the live status row is not used.
- FR-6. `/workflow` with no argument prints workflows, the active stack and
  saved runs with their ids and status, in a bounded list.
- FR-7. A saved, resumable run adds `◆ <workflow> · stopped` to the status
  segment (UXR-04 FR-5 owns the label) until resumed or discarded.
- FR-8. `format_session_conflict` includes the start time and the `attach`
  command; the pid stays in the log, not on screen.
- FR-9. Tool previews collapse consecutive identical lines (`(x200)`) before the
  line budget is applied (`tui/tool_summary.py`).

## 6. Non-functional requirements

- **Start-up time.** Resume cost must stay within `tui.first_frame.*` and the
  resume benchmark (`scripts/bench_resume_transcript.py`, 100 000 events); the
  turn-first selection reads from the tail as today and stops early.
- **First-prompt module budget.** The card is built from data the resume path
  already reads; `welcome.py` is loaded already; no new module-level import
  (`tui.first_prompt.modules` 400, tolerance 0).
- **Privacy.** The card prints the title and directory the user already sees;
  nothing from the log beyond the window is read to build it.
- **Replay safety.** Nothing is appended to the log by the replay; truncated
  rows are presentation only.
- **Types.** `ResumeCard` is a frozen dataclass; no `Any`.

## 7. Acceptance criteria

1. Resuming a 12-turn synthetic session prints the card, a divider with
   `N of 12 turns shown`, and exactly those N most recent turns in order.
2. The 29 KB answer shows its first 40 rows and the `more` row; `/history`
   shows all of it.
3. No text printed below the status line; page notices appear above the
   composer and name keys that exist.
4. With a saved run, `/workflow` lists it and the status line shows
   `stopped`; after `/workflow resume` the label clears.
5. Resuming an open session prints the three-line conflict message and exits
   non-zero without a traceback.
6. A tool preview of 200 identical lines shows one line with `(x200)`.
7. `scripts/bench_resume_transcript.py --events 100000` regresses by under 10%.

## 8. Test plan

- Unit: preview selection (turns, invisible events, bytes) in
  `tests/unit/test_session_log_preview.py`; truncation row; `format_session_conflict`;
  tool-preview collapse in `tests/unit/test_tool_summary.py`.
- Integration: build a log with `tests/transcript_support`, resume through the
  real bootstrap, read the pyte screen.
- E2E: add to `tests/e2e/test_first_run_e2e.py`'s style a resume case; conflict
  case with a live lease file.
- Performance: the existing resume benchmark and `tests/performance`.

## 9. Rollout and compatibility

No log format change. `[behaviour] resume_transcript_turns` keeps its meaning
(turns); the event budget becomes an internal ceiling. Update
`docs/guides/tui.md` (Resumed transcript) and `docs/guides/configuration.md`.

## 10. Files to change

`src/agenthicc/runners/tui_session.py`, `tui/welcome.py`,
`tui/runtime/session_log.py`, `tui/workspace/workspace.py`,
`tui/workspace/appender.py`, `tui/tool_summary.py`,
`runners/session_lease.py`, `tui/workspace/components.py`,
`docs/guides/tui.md`, `docs/guides/configuration.md`.

## 11. Risks

- A card on every resume adds rows the user may not want; `[ui] banner = "off"`
  turns it off with the banner.
- Truncating an answer at 40 rows may cut inside a code fence; truncate at a
  block boundary using UXR-03's `split_committable`.

## 12. Traceability

TUX-06 §2.6 (the replay divider: promised, not seen here), TUX-09
(transcript view), PRD-279 (resumability of workflow state: restored, but not
shown), AGI-04 (retry keeps launch configuration). None covers the card, the
oversized answer, the notice placement or `/workflow` with no argument.
