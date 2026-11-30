---
title: "UXR-02: Transient notices reach the screen, through one channel"
status: Proposed
version: 1.0.0
date: 2026-11-30
scope: "the one-line, self-dismissing messages a command or key gives the operator ('The diagnostics log is empty', 'Copied', 'Switched to Plan mode', 'Press Ctrl+C again to exit'): which of the two competing channels draws them, how long each stays, and what happens when nothing draws them"
related_prds: [UXR-01, TUX-08, TUX-02, AGX-13, BEAU-4]
tags: [tui, notices, feedback, accessibility]
---

# UXR-02: Transient notices reach the screen, through one channel

Priority P0. Evidence: 3 VERIFIED, 1 LEAD. Depends on nothing; UXR-04 reuses the
channel for its key hints.

## 1. Problem and evidence

TUX-08 §2.2 promised that a one-line confirmation "replaces the status line's
right segment for 4 s". Its implementation record says the status-line display
"is wired by the TUX-02 integrator". Nothing wired it.

### 1.1 `/logs` with an empty log gives no feedback at all (VERIFIED)

Steps: fresh scratch `HOME`, scripted provider, `agenthicc --mode safe` from an
empty directory, 120x42 tmux pane; accept the directory prompt; run a turn;
type `/logs`, Enter; capture the pane every 0.5 s for 3 s.

```text
❯ /logs                       <- accepted, composer cleared
 ● Idle · opus-4.8 · workflow default · ≈↑0 ↓180        ? shortcuts
                              <- six captures over 3 s: nothing else appears
```

The handler `_cmd_logs` opens the view, and the controller answers an empty log with
`self.notify("info", "The diagnostics log is empty.")`
(`tui/transcript/controller.py`, `_open`). The text never appears. The same holds
for every one-line `info` or `success` that goes through `CommandContext.notify`
(69 call sites of `ctx.notify`; 18 of them `info` or `success`).

The route, read from source: `CommandContext.notify` (`commands/command.py:189`)
calls `transient_notify`, which `tui_session.py:4846` binds to
`ConversationStore.notify` (`tui/conversation_store.py:813`). That sets
`ConversationStore.transient_notice` (`:356`). The only subscriber of that
signal is the `Announcer` (`tui/workspace/announcer.py:58`, `:134`), which
speaks to screen-reader users. No status-line, frame or component code reads it
(`grep -rn transient_notice src/` finds only the store and the announcer).
So a sighted user is told nothing, and a screen-reader user is told something a
sighted user is not: the two audiences see different products.

### 1.2 A second, older channel does draw, but briefly and unevenly (VERIFIED)

`ConversationStore.notify_transient` (`:851`, 118 call sites) stacks lines
under the status row and removes each after 2 s. `/workflow nosuchname` printed
`⚠ Unknown workflow: 'nosuchname'  (available: code_plan, copy_website, ... )`,
a 150-character line that wraps to two rows with no indent and vanishes after
two seconds, too soon to read the list of valid names it exists to give. The
same channel prints `Switched to Plan mode` after Shift+Tab, in the scrollback,
as a persistent `❖` row, so the same event is "transient" in one path and
persistent in another.

### 1.3 "Press Ctrl+C again to exit." never leaves (VERIFIED)

`UnifiedInputSession._ctrl_c_sequence` (`tui/input/unified_session.py:464-471`)
sets `conversation.notification` with no timer. With an idle composer, press
Ctrl+C once; capture at +0.5, +1.5, +3, +5, +8 and +12 s: the line is still
there at +12 s (and at +31 s in a second run). Only typing a key clears it
(`tui/input/capabilities.py:137`). A user who pressed Ctrl+C once, thought
better of it and walked away has a terminal that is armed to quit for as long
as the line stays (the second press quits regardless of the elapsed time).

### 1.4 Two channels, two vocabularies (LEAD)

`notification` (a string, stacked, 2 s) and `transient_notice` (a `Notice`, one
at a time, 4 s) are separate signals with separate timers and separate
subscribers. Which one a caller gets depends on who wrote the call. Confirm by
listing every caller and the channel it reaches; the counts above suggest a
third of command feedback is on the channel nothing draws.

## 2. Goals

1. Every transient message is drawn for sighted users and announced to
   screen-reader users, from one channel.
2. A message stays long enough to read, and no message is armed forever.
3. Nothing a transient notice said is lost: it can be recalled.

## 3. Non-goals

- Changing which messages are persistent (printed to the scrollback). TUX-08
  §2.2's split stands.
- A notification centre or history UI (a recall line is enough).

## 4. Product contract

A transient notice is one `Notice` (severity, text). It is drawn on the row
directly under the status line, the row `notify_transient` uses today, so no
layout row is added. Severity shows by glyph and word as in TUX-08, never by
colour alone.

| Severity | Stays | Cleared early by |
|---|---|---|
| `info`, `success` | `max(4 s, 60 ms x characters)`, capped at 12 s | a newer notice |
| `warning`, `error` | until the next key press, at least 4 s | the next key press |
| exit-armed ("Press Ctrl+C again to exit.") | 3 s | any key; the arming also lapses after 3 s |

A long notice wraps under itself with a two-column indent and is never cut.
Every transient notice is also written to the diagnostics log at info level
(`tui/diagnostics.py`), so `/logs` shows what flashed past.

## 5. Functional requirements

- FR-1. `ConversationStore.notify(severity, text, *, duration=None)` is the only
  way to show a transient notice. The `notification` signal, `_NotificationEntry`,
  `_notification_lines`, `notify_transient` and `_sync_notification_signal` are
  deleted, and all 118 `notify_transient` and 27 `notification.set` call sites
  are converted (replace, do not layer; no alias).
- FR-2. The live block draws `transient_notice` under the status line
  (`tui/workspace/components.py`; `workspace.py:185` already lists the signal
  as a redraw dependency to move to `transient_notice`). The announcer keeps
  its subscriber; it now speaks the same text the screen shows.
- FR-3. Durations follow the table in section 4. `TRANSIENT_NOTICE_S` becomes a
  function of the text, with the cap in one named constant.
- FR-4. The exit-armed state is a field of the session, not of the notice: the
  first Ctrl+C arms it for 3 s, a second Ctrl+C inside 3 s exits, a second one
  later only re-arms (`unified_session.py`).
- FR-5. The `Switched to X mode` confirmation uses the transient channel and
  prints no scrollback row (the mode is in the rule above the composer and the
  status line; see UXR-05).
- FR-6. Every notice also goes to the diagnostics log; `/logs` is unchanged.
- FR-7. A notice raised while a dialog owns the screen is held and shown when
  the dialog closes, unless its duration would already have elapsed.

## 6. Non-functional requirements

- **First-prompt module budget.** The change moves code between modules that are
  already imported on the first-prompt path; it adds no import. The
  `tui.first_prompt.modules` ratchet (400, tolerance 0,
  `docs/reference/performance-budgets.json`) must not move.
- **Types.** No `Any`. `Severity` is the existing literal type.
- **Redraw cost.** A notice change redraws one row; AGX-11's frame scheduler
  coalesces it. `tests/performance` idle CPU budgets must not regress.
- **Accessibility.** With `screen_reader = true` the notice is announced once,
  not drawn and announced; with `reduced_motion` it does not animate.

## 7. Acceptance criteria

1. With an empty diagnostics log, `/logs` shows `The diagnostics log is empty.`
   on the row under the status line within 100 ms and removes it after at least
   4 s (pyte screen at t+0.1 s and t+4.5 s).
2. `/workflow nosuchname` keeps the full list of valid names on screen for at
   least 6 s and wraps it with an indent.
3. After one Ctrl+C on an idle composer, the hint is gone after 3 s; a second
   Ctrl+C after 4 s does not exit.
4. `grep -rn "notify_transient\|notification\.set\|_NotificationEntry" src/ tests/ docs/`
   returns nothing.
5. A transient notice raised during an approval dialog appears after the dialog
   closes.
6. Every transient notice shown is present in the diagnostics log.

## 8. Test plan

- Unit: `tests/unit/test_transient_notice_render.py` renders the live block with
  a notice set and asserts the row (reuse `tests/unit/test_notice_transient.py`
  fixtures); duration function table test; exit-arming test with a fake clock
  in `tests/unit/test_composer_tux04.py`'s style.
- Integration: a `CommandContext` built the way `tui_session.py:4846` builds it,
  running `/logs` against an empty log, asserting the signal and the drawn row.
- E2E: extend `tests/e2e/test_transcript_view_e2e.py`'s pyte harness with the
  `/logs` empty-log case and the Ctrl+C arming case (steps in 1.1 and 1.3).
- Lint: a test that fails if `conversation_store.py` defines a second transient
  channel (names in AC 4).

## 9. Rollout and compatibility

One release; internal API only. The two signals' deletion is a breaking change
for any out-of-tree plugin that calls `notify_transient`; none is shipped in
this repository. Document the single `notify` in `docs/guides/tui.md` (Notices)
and `architecture/`, and remove the two-channel wording.

## 10. Files to change

`src/agenthicc/tui/conversation_store.py`, `tui/workspace/components.py`,
`tui/workspace/workspace.py`, `tui/workspace/announcer.py`,
`tui/input/unified_session.py`, `tui/input/capabilities.py`,
`commands/command.py`, `runners/tui_session.py` (118 + 27 call sites),
`tui/diagnostics.py`, `docs/guides/tui.md`.

## 11. Risks

- A message that was swallowed now appears: some commands call `ctx.notify` for
  noise. Review the 18 `info`/`success` sites and demote chatter to the log.
- Holding notices behind a dialog (FR-7) must not delay an error that the
  dialog is about; errors always show at once.

## 12. Traceability

TUX-08 §2.2 (transient notices) and its amendment "the status-line display is
not wired here"; AGX-13 (screen-reader announcements); BEAU-4 §4.3 (announcement
text is literal). This PRD completes the first and keeps the other two.
