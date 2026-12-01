---
title: "UXR-02: Transient notices reach the screen, through one channel"
status: Proposed
version: 1.1.0
date: 2026-11-30
scope: "the one-line, self-dismissing messages a command or key gives the operator ('The diagnostics log is empty', 'Copied', 'Press Ctrl+C again to exit'): that a command's feedback is drawn at all, and that the exit hint does not stay armed forever"
related_prds: [UXR-01, TUX-08, TUX-02, AGX-13, BEAU-4]
tags: [tui, notices, feedback, accessibility]
---

# UXR-02: Transient notices reach the screen, through one channel

> **Revision 1.1.0 (2026-12-01).** The owner reviewed this PRD and ruled that the older
> stacked channel (`ConversationStore.notify_transient`: lines under the status row, removed
> after 2 s, a `⚠` line that wraps, and the persistent `❖ Switched to X mode` row) **is correct
> behaviour**. The former section 1.2 and everything that existed only to change that channel
> (deleting it, a per-text duration function, wrapping with an indent, removing the mode-switch
> row) are removed. What remains are the two defects that are not about that channel's
> behaviour.

Priority P0. Evidence: 2 VERIFIED, 1 LEAD. Depends on nothing; UXR-04 reuses the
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

### 1.2 "Press Ctrl+C again to exit." never leaves (VERIFIED)

`UnifiedInputSession._ctrl_c_sequence` (`tui/input/unified_session.py:464-471`)
sets `conversation.notification` with no timer. With an idle composer, press
Ctrl+C once; capture at +0.5, +1.5, +3, +5, +8 and +12 s: the line is still
there at +12 s (and at +31 s in a second run). Only typing a key clears it
(`tui/input/capabilities.py:137`). A user who pressed Ctrl+C once, thought
better of it and walked away has a terminal that is armed to quit for as long
as the line stays (the second press quits regardless of the elapsed time).

### 1.3 Two ways to raise a notice, only one of them drawn (LEAD)

`notification` (the stacked, drawn channel that `notify_transient` feeds) and
`transient_notice` (a `Notice`, which only the announcer reads) are separate signals.
Which one a caller reaches depends on who wrote the call. Confirm by listing every caller
and the signal it reaches; the counts above suggest a third of command feedback is on the
signal nothing draws. The drawn channel's own behaviour is not in question (see the
revision note).

## 2. Goals

1. Every notice a command raises through `CommandContext.notify` is drawn for sighted users
   as well as announced to screen-reader users, by the channel that already draws the other
   transient lines, with that channel's existing look and timing.
2. The exit hint does not stay armed: it lapses, and the arming lapses with it.
3. Nothing a command's notice said is lost: it can be recalled with `/logs`.

## 3. Non-goals

- Changing the drawn channel: its 2 s timer, its stacking, its wrapping, the glyph and
  wording of its lines, which lines it prints to the scrollback (for example
  `❖ Switched to X mode`) and the 118 `notify_transient` and 27 `notification.set` call
  sites. All of it stays as it is.
- Changing which messages are persistent (printed to the scrollback). TUX-08 §2.2's split
  stands.
- A notification centre or history UI (a recall line is enough).

## 4. Product contract

A notice raised through `ConversationStore.notify(severity, text)` is drawn exactly as a
`notify_transient` line is today: on the rows directly under the status line, removed after
the same time, with the same severity glyph and word (never colour alone). No layout row is
added. The notice is announced once to screen-reader users, as today.

| Case | Behaviour |
|---|---|
| A command's `info`, `success`, `warning` or `error` notice | Drawn like any other transient line, then removed by the existing timer |
| Exit-armed ("Press Ctrl+C again to exit.") | Shown for 3 s, cleared by any key; the arming lapses after 3 s |

Every notice raised through `notify` is also written to the diagnostics log at info level
(`tui/diagnostics.py`), so `/logs` shows what flashed past.

## 5. Functional requirements

- FR-1. `ConversationStore.notify(severity, text)` draws its notice through the existing
  stacked channel, in addition to setting `transient_notice` for the announcer. There is one
  drawing path. A caller that today raises the same event through both `notify` and
  `notify_transient` is changed to raise it once (it would otherwise show twice). No
  `notify_transient` or `notification.set` call site is otherwise touched, and nothing is
  deleted.
- FR-2. The announcer keeps its subscriber and speaks the same text the screen shows; a
  notice is announced once, not twice.
- FR-3. The exit-armed state is a field of the session, not of the notice: the first Ctrl+C
  arms it for 3 s, a second Ctrl+C inside 3 s exits, a second one later only re-arms
  (`unified_session.py`). The hint is removed when the arming lapses.
- FR-4. Every notice raised through `notify` also goes to the diagnostics log; `/logs` is
  unchanged.
- FR-5. A notice raised through `notify` while a dialog owns the screen is held and drawn
  when the dialog closes, with its normal timer; an `error` always shows at once.

## 6. Non-functional requirements

- **First-prompt module budget.** The change adds no import on the first-prompt path. The
  `tui.first_prompt.modules` ratchet (`docs/reference/performance-budgets.json`) must not
  move.
- **Types.** No `Any`. `Severity` is the existing literal type.
- **Redraw cost.** A notice change redraws the rows it already redraws; AGX-11's frame
  scheduler coalesces it. `tests/performance` idle CPU budgets must not regress.
- **Accessibility.** With `screen_reader = true` a notice is announced once; with
  `reduced_motion` it does not animate.

## 7. Acceptance criteria

1. With an empty diagnostics log, `/logs` shows `The diagnostics log is empty.` on the rows
   under the status line within 100 ms (pyte screen at t+0.1 s), and it is gone by the
   existing timer (pyte screen after the channel's 2 s).
2. After one Ctrl+C on an idle composer, the hint is gone after 3 s; a second Ctrl+C after
   4 s does not exit.
3. Every notice raised through `ctx.notify` is drawn: a test that runs each of the 18
   `info`/`success` sites' commands through a `CommandContext` built as `tui_session.py:4846`
   builds it, and asserts the drawn rows.
4. The drawn channel is unchanged: its existing tests pass without edits, and `/workflow
   nosuchname` still prints its 2 s `⚠ Unknown workflow` line and `Shift+Tab` still prints the
   persistent `❖ Switched to Plan mode` row.
5. A notice raised through `notify` during an approval dialog appears after the dialog
   closes.
6. Every notice raised through `notify` is present in the diagnostics log.

## 8. Test plan

- Unit: a store-level test that `notify` produces a drawn line and sets `transient_notice`;
  the live block renders it (reuse `tests/unit/test_notice_transient.py` fixtures);
  exit-arming test with a fake clock in `tests/unit/test_composer_tux04.py`'s style.
- Integration: a `CommandContext` built the way `tui_session.py:4846` builds it, running
  `/logs` against an empty log, asserting the signal and the drawn row.
- E2E: extend `tests/e2e/test_transcript_view_e2e.py`'s pyte harness with the `/logs`
  empty-log case and the Ctrl+C arming case (steps in 1.1 and 1.2).
- Regression: a test that fails if a notice raised once through `notify` is drawn twice.

## 9. Rollout and compatibility

One release; internal API only; nothing is deleted. Document the behaviour in
`docs/guides/tui.md` (Notices): a command's notice is drawn like any transient line, and the
exit hint lapses after 3 s.

## 10. Files to change

`src/agenthicc/tui/conversation_store.py`, `tui/workspace/announcer.py`,
`tui/input/unified_session.py`, `tui/input/capabilities.py`, `commands/command.py` and
`runners/tui_session.py` as needed for FR-1 and FR-5, `tui/diagnostics.py`,
`docs/guides/tui.md`.

## 11. Risks

- A message that was swallowed now appears: some commands call `ctx.notify` for noise.
  Review the 18 `info`/`success` sites and demote chatter to the log.
- Holding notices behind a dialog (FR-5) must not delay an error that the dialog is about;
  errors always show at once.
- A caller that raised the same event through both signals would now show it twice (FR-1).

## 12. Traceability

TUX-08 §2.2 (transient notices) and its amendment "the status-line display is
not wired here"; AGX-13 (screen-reader announcements); BEAU-4 §4.3 (announcement
text is literal). This PRD completes the first and keeps the other two.
