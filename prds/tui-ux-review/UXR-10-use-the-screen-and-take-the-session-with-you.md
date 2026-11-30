---
title: "UXR-10: Use the whole screen, and let the operator take the session with them"
status: Proposed
version: 1.0.0
date: 2026-11-30
scope: "overlay and report widths (/help, /skills, /status), the transcript view's turn rows against the live scrollback, and getting a readable copy of a long session out of the TUI"
related_prds: [UXR-01, UXR-07, TUX-05, TUX-09, TUX-10, AGX-13]
tags: [tui, layout, transcript, export, ergonomics]
---

# UXR-10: Use the whole screen, and let the operator take the session with them

Priority P2. Evidence: 5 VERIFIED, 2 LEAD.

## 1. Problem and evidence

Setup: scratch `HOME`, scripted provider, 120x42 tmux pane unless stated.

### 1.1 `/help` is 60 columns wide on a 120-column terminal (VERIFIED)

```text
────────────────────────────────────────────────────────────   (60 of 120 columns)
  Session
  ▌ /background              Detach the active session into a bac…
    /cancel                  Cancel the currently running intent
    /commands                List all registered commands with th…
    /compact                 Summarise conversation history to fr…
```

The rule is `g.rule * 60` (`tui/workspace/overlays/help.py:121,123,129,169`), a
literal. Descriptions are cut with `…` while 60 columns to the right are empty.
At 200 columns the overlay is a narrow strip on the left; at 60 columns it is
the only size that fits.

### 1.2 `/skills` is 72 columns and every row says `aliases: (none)` (VERIFIED)

`/skills` draws `rule * 72` (`overlays/registry_list.py:77,149,190`) and cuts each
description at about 50 characters (`:40`):

```text
  ▌ $architect    user · aliases: (none)  System design, API planning, and architecture revie…
    $commit       user · aliases: (none)  Generate commit messages, prepare changelog entries…
```

The words `aliases: (none)` are repeated on all eight rows and use the space
the description needs; the rows' own selection opens the full text.

### 1.3 `/status` breaks paths in the middle of a word (VERIFIED)

```text
  Log:
/<scratch>/.agenthicc/sessions/1e8622ee-f946-4fbf-8ff5-648ea136848e/conversat
ion.jsonl
  Memory:
/<scratch>/.agenthicc/sessions/1e8622ee-f946-4fbf-8ff5-648ea136848e/conversat
ion-journal.jsonl
```

At 120 columns the value is printed after its label with `console.print`
(`commands/builtins.py:1440-1441`) and the terminal hard-wraps at column 120,
inside `conversation.jsonl`. A copied path is broken by a newline. Each value
should sit on its own indented line, shortened with `~`, and wrapped (if it must
wrap) at a path separator.

### 1.4 The transcript view prints rows the live scrollback does not (VERIFIED)

`/history` on a three-turn session:

```text
   1 ❯ hello there
     Working on step 1. ...
     ✾ Worked for 14s | 6:45 PM
     ✾ Done in 14s | 6:45 PM          <- the live scrollback printed only the first row
   3 ❯ SLOW please
     ✾ Interrupted after 13s | 6:46 PM
       └ nothing was changed
     ✾ Done in 13s | 6:46 PM          <- the guide says an interrupted request prints no total
```

`docs/guides/tui.md` says the total follows only when it adds something and that
a request which ended interrupted prints none. The live appender implements
that (`_render_activity_complete`, `appender.py:1498-1530`, state
`_activity_turns` and `_activity_stopped`); the view renders pages of events
through `print_events` with that state absent or reset, so it prints a total
after every turn (LEAD on the exact cause: read `tui/transcript/` and
`print_events`; confirm by replaying one page then the next).

### 1.5 There is no readable export of a session (VERIFIED)

The 47 registered slash commands (`commands/builtins.py`) include `/history`,
`/logs` and `/rewind`; none exports or copies. `agenthicc sessions export` writes
a redacted JSON document. In the transcript view `y` copies one item. For a
long session (hundreds of records, a journal of ten megabytes) the options for
a colleague or a bug report are: select with the mouse across a scrollback that
the terminal may have already truncated, or hand over redacted JSON.

### 1.6 Copy depends on OSC 52 and does not say whether it worked (LEAD)

`y` and any `/copy` path rely on terminal clipboard support. A multiplexer or a
terminal with OSC 52 disabled drops it silently. Confirm in tmux with
`set-clipboard off`: press `y` in `/history` and look for any acknowledgement or
fallback (a file path, a message).

### 1.7 Resize inside an overlay (LEAD)

The overlays above compute widths once from literals. Confirm whether `/help`
and `/skills` re-layout when the pane is resized while open; given §1.1 they
probably do not use the width at all. UXR-05 §1.8 covers the live block; the
overlay path is separate.

## 2. Goals

1. Overlays and reports use the terminal's width, with a floor of 60 columns.
2. The transcript view and the live scrollback print the same turn rows.
3. A session can be exported as readable text from the TUI and from the CLI.

## 3. Non-goals

- Changing the redacted JSON export, which is a different, machine-readable
  contract.
- A rich HTML export.

## 4. Product contract

- `/help`, `/skills`, `/commands`, `/tools` and `/status` lay out at
  `min(terminal width, 120)` columns (at least 60) and re-layout on resize.
  Description columns take the remaining width; `aliases` appear only when there
  are some.
- `/status` prints `label:` and then the value on its own line, indented and
  shortened with `~` (`Log: ~/.agenthicc/sessions/1e8622ee.../conversation.jsonl`).
- The transcript view prints exactly the rows the live scrollback printed for the
  same events.
- `/export [path]` writes the session as Markdown (or plain text with
  `--text`) to `path` or `~/.agenthicc/exports/<title>-<id8>.md`, prints the
  path in a notice, and says what it left out. `/copy` copies the last answer;
  `/copy all` the visible conversation. When the clipboard is not available
  `/copy` writes the same text to a file and says so.
- `agenthicc sessions export <id> --format markdown` shares the renderer.

## 5. Functional requirements

- FR-1. Overlay widths come from one `overlay_width(console)` helper in
  `tui/workspace/overlay.py`; the literals 60 and 72 are deleted.
- FR-2. `_cmd_status` formats values through `format_value(label, value, width)`
  that shortens home paths and wraps only at `/`; the `Log` and `Memory` rows
  keep the full path available through `/status --full`.
- FR-3. `print_events` carries the appender's activity state across pages, or the
  view renders `activity_complete` rows from a pure function shared with the
  appender (one implementation, not two).
- FR-4. `tui/transcript/export.py`: a pure function from a stream of
  `ConversationEvent` to Markdown or text, reusing `plain_text` from
  `tui/transcript/text.py`; secrets are redacted by the same function the JSON
  export uses.
- FR-5. `/export` and `/copy` are registered in `commands/builtins.py` and in
  the trigger picker; `CommandContext` gains `export_transcript` and
  `copy_text` callables, the latter with a file fallback.
- FR-6. The skills list hides `aliases:` when empty and puts the description in
  the remaining width.

## 6. Non-functional requirements

- **First-prompt module budget.** Export and the clipboard fallback are imported
  inside the command handlers; `tui.first_prompt.modules` (400, tolerance 0) and
  the `cli.help.modules` budget in `docs/reference/performance-budgets.json`
  must not move.
- **Privacy.** Export redacts what the JSON export redacts and writes the file
  with mode 0600; the notice states that the file is unredacted for the model's
  text only if that is true (decision, section 11).
- **Bounded cost.** Export streams the log in pages (as `SessionLogSource` does)
  and never loads a 13 MB journal into memory.
- **Accessibility.** Width follows `COLUMNS`/the terminal, so a screen-reader
  user's 40-column setting is respected down to the floor; ASCII glyph rules.
- **Types.** No `Any`.

## 7. Acceptance criteria

1. At 200 columns `/help` descriptions are not truncated below 120 columns of
   content; at 60 columns it still fits.
2. No `/status` line contains a path broken inside a file name at 80, 120 or 200
   columns.
3. For a recorded session, the multiset of turn rows printed by the live appender
   and by the transcript view is equal.
4. `/export` on a 100-turn session writes a Markdown file whose turns, tool rows
   and notices are in order and which contains no redacted secret from the
   fixture.
5. `/copy` with no clipboard writes a file and names it in the notice.
6. `/skills` shows no `aliases: (none)` text.

## 8. Test plan

- Unit: `tests/unit/test_overlay_width.py` (per width table),
  `tests/unit/test_status_report_wrap.py`, `tests/unit/test_transcript_export.py`
  (golden Markdown for a fixture log), `tests/unit/test_activity_rows_shared.py`.
- Integration: view-versus-appender equality on a recorded log built with
  `tests/transcript_support`.
- E2E: pyte harness for `/help` at three widths and for `/export` through the
  composer.
- CLI: `tests/unit/test_sessions_export_markdown.py`.

## 9. Rollout and compatibility

New commands appear in `/help` and the picker; `docs/guides/commands.md`,
`docs/guides/tui.md` and `llms-full.txt` (if a public symbol is added) are
updated in the same change. The 60/72 literals disappear; no setting.

## 10. Files to change

`src/agenthicc/tui/workspace/overlays/help.py`, `overlays/registry_list.py`,
`tui/workspace/overlay.py`, `commands/builtins.py`, `commands/command.py`,
`tui/statusline.py`, `tui/workspace/appender.py`,
`tui/transcript/` (view, new `export.py`), `cli/commands/sessions.py`,
`docs/guides/tui.md`, `docs/guides/commands.md`.

## 11. Decisions for the owner

1. Whether an exported transcript redacts the model's own text. The JSON export
   does; a Markdown file meant to be read by a colleague arguably should too, at
   the cost of readability. Recommended: redact secrets only (the same patterns),
   keep prose.

## 12. Traceability

TUX-05 (pickers), TUX-09 (transcript view: `y` copy and `e` pager exist),
TUX-10 (turn rows), AGX-13 (accessibility). No shipped PRD proposes a readable
export (`grep -rniE "transcript export|/export" prds/` finds nothing outside this series).
