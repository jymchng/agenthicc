---
title: "UXR-08: Start-up says what it is doing, and says no to terminals it cannot serve"
status: Proposed
version: 1.0.0
date: 2026-11-30
scope: "the first seconds of a session and the terminals around it: feedback while the agent runtime starts, start-up diagnostics printed before the header, a start in a non-UTF-8 locale, a start with stdin or stdout that is not a terminal, and the catch-all start-up error"
related_prds: [UXR-01, UXR-02, TUX-03, TUX-08, AGX-13, AGX-14]
tags: [tui, startup, terminal, locale, accessibility]
---

# UXR-08: Start-up says what it is doing, and says no to terminals it cannot serve

Priority P1. Evidence: 7 VERIFIED, 3 LEAD. Independent; §1.4 and §1.5 (a crash
and a silent exit) are the urgent part.

## 1. Problem and evidence

Setup: scratch `HOME` (fresh unless stated), scripted provider, empty working
directory, tmux panes at the sizes named.

### 1.1 The first turn of a session shows `Idle` for ten seconds (VERIFIED)

Steps: fresh `HOME`, accept the directory prompt, send `hello there`, capture
every 1.2 s for 7 s.

```text
❯ hello there
─────────────────────────────── hello there · Safe ─
❯ @ adds a file
 ● Idle · opus-4.8 · workflow default                                 ? shortcuts
   (identical at +1.2, +2.4, +3.6, +4.8, +6.0, +7.2 s)
...
✾ Worked for 14s | 6:45 PM
```

The scripted provider answers within 3.5 s. A second prompt in the same
session shows `Thinking` at once and finishes in 3-5 s; a second fresh process
took 5 s for its first turn. The cold first turn spends about ten seconds
building the agent runtime after the first frame (the guide: "the agent runtime
that loads after the first frame (provider-journal restoration and the provider
itself)", `/startup`) while the status line says `Idle` and the prompt is
echoed as sent. Nothing on screen says the message was accepted and is waiting.

### 1.2 A start-up diagnostic is printed above the header, raw (VERIFIED)

Steps: create `~/.agenthicc/skills/broken-skill/notes.txt` (a directory with no
`SKILL.md`), then `agenthicc --mode safe --workflow code_plan`.

```text
Skill discovery:
/<scratch>/.agenthicc/skills/broken-s
kill: SKILL.md is missing (missing-skill-file)
 ◆ agenthicc 0.1.0
   opus-4.8 · anthropic · Safe mode
```

`tui_session.py:1420` defers extension discovery for a plain interactive start
only (`resume_id is None and workflow_name is None`); every other start runs it
before the first frame and prints each non-info diagnostic with
`console.print(f"[yellow]Skill discovery: {diagnostic}[/yellow]")` (`:1451-1453`)
above the banner. It is not a `Notice` (no severity word, no marker), it prints
the whole absolute path, wrapped mid-word at the terminal width, and tells the
user neither what to do nor that the session is fine.

### 1.3 The same start with `--resume` (LEAD)

Resuming with the same broken skill directory printed no diagnostic and no
banner either (the first scrollback row was a replayed event). Whether the
diagnostic was swallowed, scrolled off or never raised is not known. Confirm by
running the §1.2 setup with `--resume <id>` and capturing from the first byte
(`tmux pipe-pane`).

### 1.4 A non-UTF-8 locale crashes the UI (VERIFIED)

Steps: `LC_ALL=C LANG=C PYTHONCOERCECLOCALE=0 PYTHONUTF8=0 TERM=linux agenthicc`
in a 100x30 pane. The screen stays blank and the process exits with

```text
TUI error: 'ascii' codec can't encode characters in position 11-89: ordinal not in range(128)
```

The traceback (obtained with a wrapper) ends at
`runners/hosted_session.py:119`, `_display`: `out.write(body)` where `out` is
`terminal_stream()` with an ASCII encoding and `body` the controller's frame,
which contains `─` and `❯`. The documented fallback exists
(`[ui] glyphs = "auto"` picks ASCII "only when the terminal output encoding is
not UTF", `tui/theme.py:514-525`), but `auto` is decided in the controller
process, whose encoding is UTF-8; the display process, whose encoding is ASCII,
never takes part. The ASCII glyph set cannot work in the one place it is meant
for. (Python 3.14's default locale coercion hides this in a casual test; the
flags above are needed to reproduce.)

The crash also strands the other half of the session. Twelve minutes after the
run above, `ps` still listed its controller process
(`python -m agenthicc.runners.hosted_session`) using about 75% of a core, with no
terminal attached, until it was stopped by hand (seen once, in the wrapper run
that produced the traceback). The display process died; nothing told the
controller, which still held the session lease (a resume would be refused,
UXR-07 §1.6). The fix therefore has two parts: a display that cannot crash on
its encoding, and a controller that exits when its display connection closes
without a detach (FR-4 and FR-7).

### 1.5 The catch-all error says nothing (VERIFIED)

`tui_session.py:8108-8110` catches every start-up exception and prints
`TUI error: {exc}`: no type, no traceback, no log path, no `--debug` hint. For
1.4 the user learns that an `ascii` codec failed, not that their locale is the
cause or what to set. TUX-08's diagnostics log exists
(`tui/diagnostics.py`, `/logs`) but the failure happens before it is installed
and writes nothing there.

### 1.6 A pipe starts the full interactive UI and exits 0 (VERIFIED)

Steps: `agenthicc --mode safe < /dev/null | cat` and
`echo "hello pipe" | agenthicc --mode safe | cat`, in a scratch directory with
a trusted workspace.

Both print the banner, composer and status line as raw cursor-control and
colour sequences, redraw them several times, then exit with status 0. The piped
text is read by nothing and the provider is never called; nothing is said.
`agenthicc --headless` is the documented path for stdin to JSON lines; a user
who pipes into the default command gets neither an answer nor an error. In a CI
step this is a silent success.

### 1.7 "Not now" leaves the directory's trust unsaid (VERIFIED, behaviour LEAD)

On `Work in <dir>?` pressing Esc (`not now`) returns to a normal prompt. The
screen shows no line saying the directory is unconfirmed, nothing about what is
limited, and the prompt asks again on the next start. Whether tools run
differently after `not now` is not stated anywhere on screen (LEAD: read
`_ask_workspace` and confirm in a session that tries a write).

### 1.8 Tip text assumes a feature the terminal may lack (LEAD)

The rotating placeholder said `Ctrl+B sends a running command or subagents to the
background`, `Ctrl+X opens the prompt in your editor` and
`Ctrl+R searches history` in different starts, including on `TERM=linux` and
under `NO_COLOR`. Tips for keys that a given terminal or multiplexer
intercepts (Ctrl+B under tmux's default prefix) are not filtered. Confirm in
tmux with the default prefix: Ctrl+B does not reach the app.

## 2. Goals

1. Accepted input always shows a state within 200 ms.
2. Nothing is printed before the header except through the notice component,
   after it.
3. A locale or terminal agenthicc cannot serve produces one clear message and a
   non-zero status; an ASCII terminal works.
4. A start-up crash leaves a log and a type.

## 3. Non-goals

- Making start-up faster (AGX-14 owns budgets); this PRD only makes the wait
  legible.
- Supporting terminals without cursor addressing.

## 4. Product contract

- Between submit and first provider byte the status segment reads
  `Starting agent` with elapsed time after 1 s; it reads `Thinking` afterwards.
- Start-up diagnostics print after the header as notices:
  `! Skill "broken-skill" has no SKILL.md and was skipped.  agenthicc skills --check`.
- With stdin or stdout not a terminal, the default command prints
  `agenthicc: the interactive UI needs a terminal. For piped input use --headless.`
  to stderr and exits with status 2.
- A display terminal whose encoding is not UTF-8 selects the ASCII glyph set and
  never receives a non-encodable byte: `terminal_stream()` encodes with
  `errors="replace"` as a last resort.
- An unexpected start-up error prints
  `agenthicc: start-up failed (UnicodeEncodeError). Details: <log path>. Re-run with --debug.`

## 5. Functional requirements

- FR-1. The `Starting agent` state comes from the agent-runtime readiness signal
  the session already has (the one `/startup` reports); `components.py` renders
  it between `Idle` and `Thinking`.
- FR-2. Diagnostics from `_discover_extensions_sync` are queued and printed as
  `Notice`s by `_print_welcome` after the header (the path shortened with `~`
  and the name shown, not the full path), for every start path.
- FR-3. `_run_tui` checks `sys.stdin.isatty()` and `sys.stdout.isatty()` before
  building the session and exits as in section 4. `--headless`, `--goal ...
  --detach` and `agenthicc config|sessions|agents ...` are exempt.
- FR-4. The hosted display sends its stdout encoding in the handshake; the
  controller's `_use_ascii` uses it (`tui/theme.py`, `runners/hosted_session.py`).
  `terminal_stream()` wraps a non-UTF stream with `errors="replace"`.
- FR-5. The catch-all in `_run_tui` writes the traceback to
  `tui/diagnostics.py`'s log (opened early enough for start-up), prints the type
  and the path, and honours `--debug` by printing the traceback.
- FR-6. `Esc` on the directory prompt adds one muted row under the header:
  `Directory not confirmed; asking again next time.` plus the limits, if any.
- FR-7. The controller treats the loss of its display connection through any
  path other than an explicit detach as a shutdown request: it persists the
  session, releases the lease and exits within 5 s (`runners/hosted_session.py`,
  `_run_controller`). A session meant to outlive its terminal is detached with
  `/background`.
- FR-8. Tips are filtered through the keymap and the multiplexer detection
  (`tui/suggestions.py`): a tip for a key known to be intercepted is not shown.

## 6. Non-functional requirements

- **First-prompt module budget.** FR-3 and FR-4 run before the session is built
  and import nothing new; FR-2 moves printing, not imports. The ratchet
  `tui.first_prompt.modules` (400, tolerance 0) and `tui.first_frame.*` budgets
  (`docs/reference/performance-budgets.json`) must hold.
- **No new dependency.** Encoding and tty checks use the standard library.
- **Accessibility.** With `screen_reader = true` the glyph set is ASCII
  regardless of locale (already so); `Starting agent` is announced once.
- **Types.** No `Any`; `StartupDiagnostic` is a frozen dataclass.
- **Exit codes.** Status 2 for a usage problem (not a terminal); 1 for a
  failure; documented in `docs/guides/startup.md`.

## 7. Acceptance criteria

1. With a provider that sleeps 8 s before its first byte, the pyte screen shows
   `Starting agent` or `Thinking` (never `Idle`) from submit until the answer.
2. With a skills directory lacking `SKILL.md`, no byte is written before the
   header, and one notice follows it; `--resume` and `--workflow` behave the
   same.
3. `agenthicc < /dev/null | cat` prints one line to stderr and exits 2;
   `echo hi | agenthicc --headless` still works.
4. With `LC_ALL=C PYTHONCOERCECLOCALE=0 PYTHONUTF8=0` the UI starts, uses ASCII
   glyphs and completes a turn.
5. A forced start-up exception prints its type and a log path, and the log
   contains the traceback; after a forced display crash no controller process
   remains after 5 s and the lease is released.
6. `Esc` on the directory prompt leaves the one-row statement.
7. Tips under `TMUX` with the default prefix never name Ctrl+B.

## 8. Test plan

- Unit: `tests/unit/test_startup_diagnostics_notice.py`,
  `tests/unit/test_not_a_terminal_exit.py` (monkeypatch `isatty`),
  `tests/unit/test_glyph_selection_display_encoding.py`,
  `tests/unit/test_suggestions_filter.py`.
- Integration: a hosted-session test with a display stream whose encoding is
  `ascii` (`io.TextIOWrapper(..., encoding="ascii")`) asserting no
  `UnicodeEncodeError` and ASCII-only bytes.
- E2E: pty test (the repo already uses ptys in `tests/e2e/test_first_run_e2e.py`)
  for criteria 1 and 3; the locale case runs as a subprocess with the flags in
  section 1.4.
- Manual: the section 1 steps at 60x20, 80x24, 120x42.

## 9. Rollout and compatibility

The not-a-terminal exit changes an accidental silent success into a failure for
scripts that pipe into the default command; document it and the `--headless`
alternative in the release notes. Locale handling only adds working cases.

## 10. Files to change

`src/agenthicc/runners/tui_session.py`, `runners/hosted_session.py`,
`tui/terminal/backend.py`, `tui/theme.py`, `tui/welcome.py`,
`tui/diagnostics.py`, `tui/workspace/components.py`, `tui/suggestions.py`,
`skills/loader.py` (diagnostic type), `docs/guides/startup.md`,
`docs/guides/tui.md`.

## 11. Risks

- Printing diagnostics after the header moves them below a banner some users
  read; a long list is capped at 3 notices and `+N more · /logs`.
- Checking `isatty` breaks harnesses that drive the TUI over a pty-less
  pipe; the tests in `tests/e2e` use ptys or fakes and are unaffected, to be
  confirmed by running them.

## 12. Traceability

TUX-03 (welcome and first run: the pre-flight and the directory prompt),
TUX-08 (diagnostics log; start-up crashes were out of scope), AGX-13
(ASCII glyphs and screen reader). None covers the first-turn wait, the locale
crash or the non-terminal start.
