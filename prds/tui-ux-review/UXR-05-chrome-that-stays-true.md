---
title: "UXR-05: Chrome that stays true"
status: Proposed
version: 1.0.0
date: 2026-11-30
scope: "the parts of the screen that describe the session and must match it: the start-up banner against the live mode, the mode-cycle key, the composer rule's title, the /status terminal line, the frame left behind at exit, and the live block after a resize"
related_prds: [UXR-01, UXR-02, TUX-02, TUX-03, AGX-11, PRD-256]
tags: [tui, status-line, banner, resize, modes]
---

# UXR-05: Chrome that stays true

Priority P1. Evidence: 6 VERIFIED, 3 LEAD. The resize part (§1.8) is the
largest change and can ship alone.

## 1. Problem and evidence

Common setup: scratch `HOME`, scripted provider, `agenthicc --mode safe` from
an empty directory in a tmux pane (120x42 unless stated).

### 1.1 The banner keeps naming the mode the session started in (VERIFIED)

```text
  /\_/\   ◆ agenthicc 0.1.0
 ( o.o )  state-driven agent operating system
  > ^ <   opus-4.8 · anthropic · Safe mode          <- printed once, at start
 ...
────────────────────── hello there · Yolo ─         <- live rule, after Shift+Tab x2
```

Steps: start in Safe, send a prompt, press Shift+Tab twice. The rule above the
composer and the status line follow (`Plan`, then `Yolo`); the banner in the
scrollback still says `Safe mode` and stays visible for the rest of the
session. `_print_welcome` (`runners/tui_session.py:4132-4160`) prints the mode
once into the scrollback; nothing updates it, and nothing can.

### 1.2 Two taps of the cycle key remove the approval gate (VERIFIED)

Shift+Tab cycles Safe, Plan, Yolo (`composer.mode_cycle`,
`tui_session.py:4355-4357`). During a running turn, two presses moved the
session from Safe to Yolo, each confirmed only by a `❖ Switched to X mode`
row. Yolo is the mode that stops asking before commands and edits. A key that
is also used to leave Plan mode (a safe direction) can, one press later, remove
every approval.

### 1.3 Which mode a running turn's next tool call uses (LEAD)

The effect of changing mode while a turn runs is not stated on screen. Confirm:
Safe mode, scripted write call, press Shift+Tab twice while the status says
`Thinking`, before the approval dialog would appear; observe whether the dialog
appears and which mode label it shows. If the running turn adopts Yolo, the
cycle key is a live permission switch and §1.2 is worse.

### 1.4 The composer rule's title changes meaning on resume (VERIFIED)

A session whose first prompt was `hello there` is titled `hello there` in the
rule (`── hello there · Safe ─`) and in `/status`. Resumed with
`agenthicc --resume <id>`, the rule reads `── Write a tiny hello module · Safe ─`,
the text of a later prompt (a goal), because the title is derived again from
the replayed history. The same session has two names depending on who asks.

### 1.5 An untitled resumed session says `new session` (LEAD)

In a copy of a real session without its metadata file (the owner's file was
unreadable to this review), the resumed rule reads `new session · Safe ─`
above a screen of replayed turns (`UNTITLED = "new session"`,
`tui/workspace/components.py:75`). Confirm: resume any session whose
`metadata.json` has no title and compare. A resumed session is not new.

### 1.6 `/status` says the terminal is not a terminal (VERIFIED)

`/status` in the tmux pane prints
`Terminal:   not a terminal · TERM tmux-256color · inside tmux`. The function
(`tui/statusline.py:337-363`, `terminal_description`) calls
`os.get_terminal_size()`, whose answer is false in the controller process; the
display process owns the tty (`runners/hosted_session.py`, which already sends
`{"type": "resize", "columns": ..., "rows": ...}` frames, `:85`). The line
exists "to compare with the width of the cut lines" (its docstring) and
reports nothing about width.

### 1.7 The frame left at exit (VERIFIED)

After two Ctrl+C presses the terminal shows, in order: the last transcript row,
an 80-column rule on a 120-column pane, the two resume lines, then the live
block's rule, empty composer and `Idle` status line, which are no longer live.

```text
────────────────────────────────────────────────────────────────────────────────
  To resume: agenthicc --resume <id>
  Or in the same directory: agenthicc --continue
───────────────── new session · Safe ─
❯ @ adds a file
─────────────────────────────────────────────────────────────────────────────────
 ● Idle · opus-4.8 · ≈↑3.5M ↓58.3k                                     ? shortcuts
```

A copied transcript ends in dead chrome. (LEAD: `--continue` is offered "in the
same directory" after a session was resumed from a directory other than the one
it was created in; confirm whether `--continue` from the shell's directory would
pick that session at all.)

### 1.8 A resize leaves ghost rows in the scrollback for good (VERIFIED)

Steps: idle after a turn at 120x42; `tmux resize-window -x 60 -y 20`; then
`-x 80 -y 24`; `-x 200 -y 50`; `-x 120 -y 42`; capture after each.

```text
at 60x20        at 80x24                       after returning to 120x42
──────────────  ────────────────────────────   ─────── (120) hello there · Safe ─
── hello there  ─────── hello there · Safe ─   ────────────────────── (partial rule)
 ● Idle ...     ❯ @ adds a file                ───────────── hello there · Safe ─
 ↓1.4k  ?short  ↓1.4k                ? shortc  ❯ @ adds a file
```

Duplicated rule fragments and a tail of the old status line (`↓1.4k ?
shortcuts`) remain above the live block at every size and are never cleaned.
`LiveRegion._erase` (`tui/workspace/live_region.py:224-232`) moves up by
`len(self._lines)`, the number of logical lines drawn. After a narrowing resize
the terminal has re-wrapped each old full-width line into two or more rows, so
the cursor moves up too few rows and the old top rows stay. AGX-11 documents
invalidation on resize (`live_region.py:13`, `:168`) but not the re-wrap.

## 2. Goals

1. Anything on screen that states a session fact is either live or labelled as
   a start-time record.
2. A cycle key cannot silently remove the approval gate.
3. One name per session; one truthful terminal line.
4. A clean exit and a clean resize.

## 3. Non-goals

- A new mode, or changing what Safe, Plan and Yolo permit (`security.py`).
- Fullscreen layout (TUX-09); it has its own resize path and is unaffected.

## 4. Product contract

- **Banner.** The mode word is removed from the banner; the rule and status
  line carry the live mode. (A first-run banner may say
  `Safe mode: asks before changing files`, labelled as the default, not the
  current state.)
- **Yolo by cycle.** Shift+Tab reaching Yolo shows `Yolo runs commands and edits
  without asking. Shift+Tab again within 3 s to confirm.` on the transient line
  (UXR-02) and does not switch until confirmed; leaving Yolo is one press. This
  is a product decision (section 12).
- **Title.** The title is the first user prompt of the session, stored once in
  metadata and never re-derived; `/rename` (if present) overwrites it. A session
  with no prompt yet is `untitled`, a resumed session without a stored title
  takes its first replayed prompt.
- **Terminal line.** `/status` reports the display terminal's size from the
  last resize frame.
- **Exit.** The live block is erased before the resume lines print; the rule is
  the terminal's width; `--continue` is shown only when the shell's directory is
  the session's directory, otherwise `--resume <id>` is the only line.
- **Resize.** After any width change the live block is fully erased and
  redrawn; no row of an old frame survives above it.

## 5. Functional requirements

- FR-1. `print_welcome` omits the mode (`tui/welcome.py`); `WelcomeInfo.mode`
  is deleted with its callers and tests.
- FR-2. The cycle action keeps its own confirmation state in the input session;
  mode manager `cycle()` is unchanged. Whether the confirmation applies during
  a running turn only, or always, follows the owner's decision (section 12).
- FR-3. Session title: store on first `user_message` in `metadata.json`; resume
  reads it. `session_title()` stops deriving from replay.
- FR-4. `terminal_description` takes the size from the display frames
  (`hosted_session.py` already receives it); `os.get_terminal_size()` is removed
  from the controller path.
- FR-5. Exit: `LiveRegion.close(erase=True)` before `show_exit_hint`
  (`tui/input/renderer.py`); the rule width is `console.width`.
- FR-6. `LiveRegion._erase` computes the rows the previous frame occupies at
  the *new* width, `sum(ceil(max(1, cell_len(line)) / width))` over the previous
  lines using the previous width's content, then moves up that many rows and
  issues erase-to-end-of-screen (`ESC[J`). It never draws a full-width line that
  fills the last column (avoids the pending-wrap row).
- FR-7. A `ReflowScreen` test helper (a small terminal model that re-wraps its
  rows on resize, as tmux and most terminals do) lives in `tests/` and backs
  the unit tests; pyte alone does not reflow.

## 6. Non-functional requirements

- **First-prompt module budget.** FR-1 and FR-4 remove work from start-up.
  FR-3 reads one more field from a file already read. No new module-level
  import; `tui.first_prompt.modules` (400, tolerance 0) must not rise.
- **Resize cost.** Erase-and-redraw on resize is bounded by the block height
  (at most the terminal's rows); the resize debounce in `workspace.py` stays.
- **Accessibility.** The confirmation text is announced; no colour-only state.
- **Types.** No `Any`; the title field is `str | None`.
- **Replace, don't layer.** `WelcomeInfo.mode` and the replay-derived title
  function are deleted, not kept as fallbacks.

## 7. Acceptance criteria

1. After Shift+Tab to Plan the scrollback contains no `Safe mode` text from the
   banner (a start-time screen, then Plan).
2. Two Shift+Tab presses from Safe do not reach Yolo until a third inside 3 s.
3. A session titled by its first prompt keeps that title in the rule, `/status`
   and after `--resume`.
4. `/status` in a tmux pane reports `120 columns x 42 rows`.
5. The screen after exit contains no `Idle` row and the rule is 120 columns on
   a 120-column pane.
6. In the `ReflowScreen` model, drawing the block at 120, resizing to 60, 80,
   200 and 120 leaves exactly one copy of each chrome row at every size.
7. A tmux-driven test (skipped without tmux) repeats the §1.8 steps and passes.

## 8. Test plan

- Unit: `tests/unit/test_live_region_reflow.py` (ReflowScreen),
  `tests/unit/test_welcome_banner.py`, title tests in
  `tests/unit/test_session_title.py`, `terminal_description` with a fake
  resize state.
- Integration: hosted session test that a resize frame reaches
  `terminal_description`.
- E2E: pyte-based exit-frame test; `tests/e2e/test_resize_tmux_e2e.py` using a
  private `tmux -L` socket, skipped when `tmux` is not on `PATH` (confirm the CI
  image has it before making it required).
- Manual: the §1.1-1.8 steps at 80x24 and 60x20 and in a second terminal
  emulator.

## 9. Rollout and compatibility

Behind no flag; the resize and exit changes are corrections. Mode confirmation
is configurable only if the owner decides so (section 12). Stored titles for
existing sessions are filled on first resume from the first replayed prompt.

## 10. Files to change

`src/agenthicc/runners/tui_session.py`, `tui/welcome.py`,
`tui/workspace/live_region.py`, `tui/workspace/workspace.py`,
`tui/workspace/components.py`, `tui/statusline.py`,
`runners/hosted_session.py`, `tui/input/renderer.py`,
`tui/input/unified_session.py`, `tui/runtime/session_log.py` (title),
`docs/guides/tui.md`.

## 11. Risks

- Erase-to-end-of-screen on resize can erase scrollback rows if the row count
  is wrong; the ReflowScreen tests exist to pin the count, and the fallback on
  any doubt is to leave the old rows (today's behaviour).
- Terminals that do not re-wrap (some multiplexers) make the row count too
  large; clamp to the terminal's height and to the block's own height.

## 12. Decisions for the owner

1. Should entering Yolo by the cycle key need a second press? Alternative: take
   Yolo out of the cycle and require `/mode Yolo` or `--mode Yolo`. Recommended:
   the second press, because it keeps muscle memory for Safe and Plan.
2. Should a mid-turn mode change apply to the running turn or the next one?
   Recommended: the next turn (§1.3 to be confirmed first).

## 13. Traceability

TUX-02 (layout and status line), TUX-03 (welcome header), AGX-11 (render
pipeline and invalidation), PRD-256. None of them covers the banner's mode, the
cycle, the re-wrapped erase or the exit frame.
