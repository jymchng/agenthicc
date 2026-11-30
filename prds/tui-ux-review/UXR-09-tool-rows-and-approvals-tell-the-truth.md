---
title: "UXR-09: Tool rows and approvals tell the truth"
status: Proposed
version: 1.0.0
date: 2026-11-30
scope: "what a tool row says about a call that was denied, a call that waited for approval and a call whose arguments are invalid, and the approval dialog's contents for calls that change nothing"
related_prds: [UXR-01, UXR-04, TUX-06, TUX-07, TOOLR-04, BEAU-3]
tags: [tui, tools, approvals, rendering]
---

# UXR-09: Tool rows and approvals tell the truth

Priority P2. Evidence: 5 VERIFIED, 1 LEAD. TUX-06 and TUX-07 shipped the row and
the dialog; this PRD is the list of cases they render wrongly or ambiguously.

## 1. Problem and evidence

Setup: scratch `HOME`, scripted provider that answers a chosen prompt with a
tool call (`write_file`, `run_bash`, and a `run_command` with a missing
argument), Safe mode, 120x42 pane. Commands in the examples are synthetic.

### 1.1 A denied call looks like a call that ran (VERIFIED)

Steps: prompt makes the model call `run_bash`; in the dialog press `4` (`No, and
tell the agent what to do instead`), type an instruction, Enter. The scrollback:

```text
● $                                                                 38.3s
...
✾ Worked for 46s | 6:53 PM
  └ 1 tool
```

The row uses the neutral `●` of a successful call, shows a duration and is
counted as `1 tool` in the turn summary. A failing command in the same session
reads `✗ $ <command>  exit 1 · 1.5s`. Nothing says `denied`. `_render_tool_complete`
(`tui/workspace/appender.py:861-905`) has branches for `failed`, `live_word` and
neither; a denial is the third.

### 1.2 The duration includes the time the operator took to decide (VERIFIED)

`● Write notes.txt  12.4s` for a write that takes milliseconds; the turn row says
`Worked for 19s` of which about 12 s was the dialog. While the dialog is open the
call is already listed as running above it (`● $ sleep 20; echo done (0s)`,
`tui/workspace/running_rows.py:173-185`, measured from `item.started_at`), and
once approved the status line says `Running ... · 12s` while the row says
`(8s)`: two clocks for one call, started at different moments.

### 1.3 The dialog asks to approve a call that cannot run (VERIFIED)

The scripted model called `run_command` without its required `argv`. The dialog
opened:

```text
╭─ Run a command ───────────────────────────────── Safe ─╮
│  $                                                      │
│  Safe mode asks before running commands.                │
```

an empty command. Approving it can only produce an error row; denying it sends
the model a refusal for an invalid call. The operator was asked to judge nothing.
The argument check must happen after the dialog, since the schema check is not
consulted by the gate (LEAD on the exact order: read `tools/approval.py:207` and
the executor's validation; confirm by logging the order for the scripted call).

### 1.4 The dialog for a no-op change is a full dialog (VERIFIED)

`write_file` of the bytes the file already holds opens `Edit a file`,
`notes.txt  +0 -0`, `● Update notes.txt  no changes`, the three allow options and
the deny option. A change that changes nothing needs no approval, and the verb
`Edit`/`Update` for a tool whose row says `Write` is a third name for one action.

### 1.5 One word for one action, in rows and dialogs (VERIFIED)

The row says `Write notes.txt`, the dialog title `Edit a file`, its detail line
`Update notes.txt`, and the guide gives the status line `Writing notes.txt`
(`docs/guides/tui.md`, the state table). TUX-06 §2 and TUX-07
define the vocabulary; the four surfaces take it from four tables.

### 1.6 Identical lines fill a preview (LEAD)

See UXR-07 §1.7: a preview that repeats one warning line five times spends its
budget on it. It belongs to this PRD's renderer (`tui/tool_summary.py`) and is
specified there (UXR-07 FR-9); confirm the collapse also applies to
`_render_failure_output`.

## 2. Goals

1. A denied, failed, skipped and successful call are four distinct rows.
2. Durations measure the call, and approval wait is shown separately.
3. The operator is never asked about a call that is invalid or changes nothing.
4. One verb per action across row, dialog, status and summary.

## 3. Non-goals

- New approval policy (`security.py`, capability gate). Only what is shown, and
  the order of validation before asking.
- Redesigning the dialog layout (TUX-07).

## 4. Product contract

```text
⊘ $ rm -r build/                                          denied by you
✗ $ pytest -q                                             exit 1 · 1.5s
● Write notes.txt                                         0.1s · waited 12s
```

(Exact glyphs from TUX-01; ASCII set: `x`, `-`.) A denied row carries the
operator's reason on the next row when one was typed. The turn summary counts
`1 tool, 1 denied`. The running row appears when the call starts, not when it
asks; while it waits it reads `waiting for approval`. The status line and the
row use the same start.

## 5. Functional requirements

- FR-1. The tool-complete payload carries `outcome: "ok" | "failed" | "denied" |
  "skipped"` and `approval_wait_ms`; `_ToolView` reads them; `duration_ms`
  excludes the wait. Old logs without the fields render as today.
- FR-2. `_render_tool_complete` gets a `denied` branch (marker `g.denied`, new
  token usage `warning`) and shows `waited N s` when the wait exceeds 2 s.
- FR-3. `running_rows` lists a call as `waiting for approval` until approved, then
  starts its clock; the status segment reads the same instant.
- FR-4. Arguments are validated against the tool's schema before
  `request_approval`; an invalid call yields a failed row
  (`✗ run_command: missing argument 'argv'`) and a normal tool error to the model,
  with no dialog.
- FR-5. A write whose content equals the file's skips the approval (the
  capability gate already computes the diff) and the row says `unchanged`.
- FR-6. One `ACTION_VERBS` table (family to row verb, dialog title, status
  gerund) in `tui/tool_summary.py` feeds `appender.py`, `dialog.py` and
  `statusline` state words; the four private tables are deleted.
- FR-7. `turn_summary.py` counts denied calls separately.

## 6. Non-functional requirements

- **First-prompt module budget.** All files are loaded after the first prompt
  (rendering and approval run on a turn); no import is added to the start-up
  path (`tui.first_prompt.modules`, 400, tolerance 0).
- **Security.** FR-5 must not skip approval for a path outside the workspace or
  for a symlink swap: the equality check runs on the resolved `WorkspaceView`
  path, after authorisation, and a changed mtime between check and write
  re-asks. FR-4 runs the same schema check as the executor, nothing weaker.
- **Replay.** New payload fields are optional; the kernel reducer is untouched
  (these are conversation-log events).
- **Accessibility.** The denied row has the word `denied`, not only a glyph or
  colour.
- **Types.** `ToolOutcome` is a `Literal`; no `Any`.

## 7. Acceptance criteria

1. Denying a call prints a `denied` row, not `●`, and the turn summary says
   `1 denied`.
2. A call approved after 12 s shows a duration under 1 s and `waited 12s`.
3. A `run_command` without `argv` shows no dialog and one failed row.
4. A `write_file` of identical content shows no dialog and `unchanged`.
5. `grep` for the four old verb tables returns nothing; one row/dialog/status
   triple for `write_file` uses `Write` consistently.
6. A log written before this change replays with the old rendering.

## 8. Test plan

- Unit: `_render_tool_complete` per outcome (`tests/unit/test_tool_rows.py`);
  `ACTION_VERBS` coverage test over every tool family in `tools/surface.py`.
- Integration: scripted `MockTransport` calling each case through the real
  approval service (`tests/integration/test_approval_outcomes.py`).
- E2E: the pyte harness for the dialog and rows (steps in section 1).
- Security: the symlink and outside-workspace cases for FR-5 in
  `tests/unit/test_workspace_access*.py`.

## 9. Rollout and compatibility

Row text changes; no setting. Update `docs/guides/tui.md` (Tool rows) and the
screenshots' captions.

## 10. Files to change

`src/agenthicc/tui/workspace/appender.py`, `tui/workspace/running_rows.py`,
`tui/workspace/dialog.py`, `tui/tool_summary.py`, `tui/turn_summary.py`,
`tools/approval.py`, `tools/executor.py`, `tui/conversation_store.py`,
`docs/guides/tui.md`.

## 11. Risks

- FR-5 interacts with approvals the user expects to see for audit reasons; the
  `unchanged` row and the log keep the record.
- A new payload field must not be required by replay readers.

## 12. Traceability

TUX-06 (tool rows), TUX-07 (dialogs), TOOLR-04 (one tool result contract: the
`outcome` field belongs to that contract if it lands first; reconcile before
implementing), BEAU-3. None distinguishes a denied row or measures approval
wait.
