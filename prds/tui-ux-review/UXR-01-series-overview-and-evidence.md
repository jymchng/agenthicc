---
title: "UXR-01: TUI UX review: series overview, method and evidence"
status: Proposed
version: 1.0.0
date: 2026-11-30
scope: "the index, order and shared constraints of the UXR series, the method and environment of the review that produced it, what already works, and what the review could not examine"
related_prds: [TUX-01, TUX-02, TUX-03, TUX-04, TUX-05, TUX-06, TUX-07, TUX-08, TUX-09, TUX-10, PRD-277, PRD-278, PRD-279, AGX-11, AGX-13, BEAU-1]
tags: [tui, ux, review, programme]
---

# UXR-01: TUI UX review: series overview, method and evidence

The UXR series (UX Review) comes from running agenthicc in tmux the way an
operator does, through the journeys of one real session, and writing down every
place the screen said less, or something else, than the truth. It follows the
TUX series (a redesign, now shipped) and finds what the redesign left behind or
never wired. Nothing here is implemented; every PRD is `Proposed`.

## 1. The programme

| PRD | Title | Priority | Needs | VERIFIED | LEAD |
|---|---|---|---|---|---|
| [UXR-02](UXR-02-transient-notices-reach-the-screen.md) | Transient notices reach the screen, through one channel | P0 | none | 3 | 1 |
| [UXR-03](UXR-03-show-the-answer-as-it-is-written.md) | Show the answer as it is written | P0 | none | 3 | 1 |
| [UXR-04](UXR-04-say-what-esc-and-ctrl-c-will-do.md) | Say what Esc and Ctrl+C will do, and what state they left | P0 | UXR-02 (channel), UXR-03 (partial answer) | 6 | 1 |
| [UXR-05](UXR-05-chrome-that-stays-true.md) | Chrome that stays true (banner, modes, title, exit, resize) | P1 | UXR-02 (confirmations) | 6 | 3 |
| [UXR-06](UXR-06-failed-provider-calls-say-why.md) | A failed provider call says why and when it stops | P1 | UXR-04 (hint wording) | 4 | 3 |
| [UXR-07](UXR-07-the-resumed-session-says-where-you-are.md) | A resumed session says where you are | P1 | UXR-03 (block split), UXR-04 (run label) | 6 | 2 |
| [UXR-08](UXR-08-start-up-and-terminals-it-cannot-serve.md) | Start-up says what it is doing and says no to terminals it cannot serve | P1 | UXR-02 | 7 | 3 |
| [UXR-09](UXR-09-tool-rows-and-approvals-tell-the-truth.md) | Tool rows and approvals tell the truth | P2 | none | 5 | 1 |
| [UXR-10](UXR-10-use-the-screen-and-take-the-session-with-you.md) | Use the whole screen; take the session with you | P2 | UXR-07 (shared truncation) | 5 | 2 |

Totals: 45 observations VERIFIED on screen, 17 LEAD (suspected from source,
each with the step that would confirm it). The series holds ten PRDs, so the
repository's rule of keeping the newest ten per series prunes nothing.

### Suggested order

1. **UXR-02** first: two later PRDs use its channel, and it is the smallest.
2. **UXR-03** and **UXR-08 §1.4-§1.6** next, in parallel: the first changes what
   every turn looks like; the second is a crash and a silent success, small and
   isolated.
3. **UXR-04**, then **UXR-05**, whose resize part (§1.8) can ship alone and
   early.
4. **UXR-06** and **UXR-07**: both change defaults or what a resume prints, and
   both want UXR-04's wording.
5. **UXR-09** and **UXR-10** last; independent of each other.

Each PRD stands alone if its dependency is skipped; the "Needs" column names
what it reuses, not what it requires to compile.

## 2. Method and environment

- **The material.** The owner's session of twelve turns (a goal_flow run
  interrupted with Esc, a skill message, then repeated failing turns) was
  copied to a scratch home. Its content is private and appears nowhere in this
  series: the owner's session contributed only UI observations (the shape of the
  resume, the notices, counts of record kinds). Every quoted screen comes from
  synthetic sessions (`Working on step N.`, `hello there`) built for the review.
- **The environment.** A scratch `HOME` per run; `agenthicc --mode safe` (and
  `--resume`) from an empty directory; a scripted Anthropic-compatible server
  (a 90-line `aiohttp` script, selected by keywords in the prompt: HTTP 500, 401,
  429, a slow or long stream, a tool call) on a free local port; lauren-ai 1.8.1.
- **The terminal.** tmux on a private socket; panes of 60x20, 80x24, 100x30,
  110x30, 120x42 and 200x50; resized live; `NO_COLOR=1`; `TERM=linux`;
  an ASCII locale; stdin and stdout that are not terminals. Captures are
  `tmux capture-pane -p`, saved per step.
- **Journeys walked.** Resume and read the restored transcript; start goal_flow,
  pause with Esc, send a message while paused, let it fail through the attempt
  budget and stop; Shift+Tab mid-turn; `/history`, `/logs`, `/rewind`,
  `/status`, `/model`, `/help`, `/skills`, `/workflow`; the `/` and `@` pickers;
  the agents hub (Ctrl+G); a skill name after `$`; a failing turn over HTTP 500,
  401 and a closed port; a long streamed answer; a 20 s command with and without
  approval, and a denied call; approvals in Safe mode; a first run in a new
  directory with and without an API key; start-up and exit.
- **Evidence labels.** VERIFIED: seen on screen in a run of this review, with the
  steps in the PRD. LEAD: suspected from source; the PRD says what would confirm
  it. A VERIFIED item's *cause* is often a LEAD; the PRD says which.

## 3. What already works (no PRD needed)

The review looked for these and found them in good order, so they are not
proposed again:

- **No colour reliance.** With `NO_COLOR=1` every state keeps a glyph or a word
  (`●`, `◆ Waiting for you`, `▌` selection); bold and reverse remain.
- **Narrow terminals.** At 60x20 the banner, composer, status line and approval
  dialogs reflow without clipping; the dialog's four options fit.
- **The missing-key first run** (TUX-03/TUX-08): `! No API key for anthropic. Set
  ANTHROPIC_API_KEY, or run /model ...` under the banner; `/model` lists each
  provider with `set OPENAI_API_KEY` where a key is missing.
- **A rejected key** ends in one clear notice with a next step (the duplicate
  row and the retry count are UXR-06).
- **The goal_flow attempt-exhaustion dialog** (PRD-274/275): a question with
  `Keep trying`, `Stop and save the run`, `Other`, and the saved run id.
- **Queued messages** show as an editable row (TUX-04), and the approval wait
  changes the status to `◆ Waiting for you · approve a command`.
- **Ctrl+B** is offered in the hint row exactly while a command runs.

## 4. Standing constraints for every UXR PRD

1. **First-prompt module budget.** `docs/reference/performance-budgets.json`
   holds `tui.first_prompt.modules` = 400 with tolerance 0, and the
   `tui.first_frame.*` and `tui.first_prompt.*` CPU and wall budgets. A UXR change
   adds no module-level import to the first-prompt path; new code is imported
   when first used (`architecture/16-dependency-map.md`).
2. **No `Any`.** New and changed signatures use concrete types; new files contain
   none (`CLAUDE.md`, Invariants).
3. **Replace, don't layer.** A superseded symbol is deleted with its callers and
   tests; the PRD names the grep that proves it.
4. **Two state containers stay separate.** `kernel.AppState` is untouched by
   this series; presentation state lives in `tui/conversation_store.py`.
5. **Privacy.** No provider text, header, key or credential-bearing URL is shown
   or logged beyond what TUX-08 already allows.
6. **Accessibility.** No state is carried by colour alone; every new row has a
   `screen_reader` wording and respects `reduced_motion`.
7. **Replay safety.** New persisted fields are optional; logs written before the
   change replay as before.
8. **Tests.** Each PRD's acceptance criteria map to the repository's existing
   harnesses: the `pyte` fake terminal and `MockTransport` of
   `tests/e2e/test_transcript_view_e2e.py`, `tests/transcript_support`, the
   unit suites named in the PRD, and, for resize and locale, a subprocess or
   tmux case that is skipped when its tool is missing.

## 5. Observation index

| Observation | Status | PRD |
|---|---|---|
| `/logs` (and every one-line command `info`) shows nothing | VERIFIED | UXR-02 §1.1 |
| Unknown-workflow list vanishes after 2 s; two notice channels | VERIFIED | UXR-02 §1.2 |
| "Press Ctrl+C again to exit." never expires | VERIFIED | UXR-02 §1.3 |
| Assistant text appears only when the turn ends; `Thinking` throughout | VERIFIED | UXR-03 §1.1-1.2 |
| An interrupted answer vanishes from screen and `/history` | VERIFIED | UXR-03 §1.3 |
| `Esc pause` / `Ctrl+C cancel` for a plain turn: same effect | VERIFIED | UXR-04 §1.1 |
| Esc and Ctrl+C discard the draft being typed | VERIFIED | UXR-04 §1.2 |
| goal_flow `paused` with no stated way out; silent resume; counter reset | VERIFIED | UXR-04 §1.3-1.4 |
| Stopped run: `paused` stays, `Done in` follows a failure, two id lengths | VERIFIED | UXR-04 §1.5 |
| `Clarify 1/5` beside `attempt 4 of 5` | VERIFIED | UXR-04 §1.6 |
| Banner says `Safe mode` after Shift+Tab to Plan or Yolo | VERIFIED | UXR-05 §1.1 |
| Two Shift+Tab presses remove the approval gate | VERIFIED | UXR-05 §1.2 |
| Resumed session's title changes; `new session` label on resume | VERIFIED / LEAD | UXR-05 §1.4-1.5 |
| `/status`: `Terminal: not a terminal` inside tmux | VERIFIED | UXR-05 §1.6 |
| Dead composer and status rows left after exit | VERIFIED | UXR-05 §1.7 |
| Resize leaves ghost chrome rows in the scrollback | VERIFIED | UXR-05 §1.8 |
| Retry line names no cause for 500 or a refused connection; no bound | VERIFIED | UXR-06 §1.1-1.2 |
| 401 retried five times; the failure printed twice | VERIFIED | UXR-06 §1.3-1.4 |
| Replay starts mid-turn, no divider, no banner | VERIFIED | UXR-07 §1.1 |
| A 29 KB answer replaced by a marker on resume | VERIFIED | UXR-07 §1.2 |
| Notices under the status line naming keys that do not exist | VERIFIED | UXR-07 §1.3 |
| Saved run invisible after resume; `/workflow` is not a list | VERIFIED | UXR-07 §1.4-1.5 |
| Open-session refusal: one line of pid and reason | VERIFIED | UXR-07 §1.6 |
| First turn shows `Idle` for ten seconds | VERIFIED | UXR-08 §1.1 |
| `Skill discovery:` line above the header, path wrapped mid-word | VERIFIED | UXR-08 §1.2 |
| ASCII locale crashes the UI and strands the controller; catch-all error without detail | VERIFIED | UXR-08 §1.4-1.5 |
| Piped stdin or stdout starts the TUI and exits 0 | VERIFIED | UXR-08 §1.6 |
| Denied call looks like a success; approval wait counted as run time | VERIFIED | UXR-09 §1.1-1.2 |
| Dialog for an invalid or no-op call; four verbs for one action | VERIFIED | UXR-09 §1.3-1.5 |
| `/help` 60 and `/skills` 72 columns wide; `/status` paths broken | VERIFIED | UXR-10 §1.1-1.3 |
| `/history` prints turn rows the live scrollback does not | VERIFIED | UXR-10 §1.4 |
| No readable export or copy of a session | VERIFIED | UXR-10 §1.5 |

## 6. Not covered by this review

- **The owner's workflow checkpoint** (`workflows/<run>/checkpoint.json`) is
  root-owned and unreadable to the review's user, and so was `metadata.json`;
  both were skipped. The resumed copy therefore lacked a stored title and any
  checkpoint-derived workflow state, and the `new session` label (UXR-05 §1.5)
  and the saved-run status line (UXR-07 §1.4) are verified only on synthetic
  sessions. A real checkpoint would confirm whether the owner's resumed run shows
  `paused`, `stopped` or neither.
- **A real provider.** Streaming granularity, token counts, retry-after headers,
  rate-limit wording and prompt-cache behaviour were driven by a scripted
  server. UXR-06 §1.5-1.6 and UXR-03's pacing need one real provider run each.
- **The SDK raising an internal error** (a `TypeError` inside the provider SDK)
  was not forced; TUX-08's `internal` kind is covered by its own tests.
- **Terminals other than tmux** (kitty, Windows Terminal, VS Code, an SSH link
  with latency), a real screen reader, mouse selection and the clipboard. The
  resize and locale findings should be repeated in a second emulator before
  UXR-05 and UXR-08 are accepted.
- **A heavily loaded host.** The review ran with load average between 1.8 and
  4.3; timings (a ten-second first turn) will differ elsewhere, and UXR-08 §1.1
  states a cause as a lead for that reason.
- **The agents hub in depth** (AGX series), the schedule and background
  surfaces, MCP, Windows and the fullscreen layout were opened but not audited.
- **Skill invocation by `$name`** reached the picker and the list but not a
  full skill turn; the skills listing findings are in UXR-10.

## 7. Verification of this series

- `uv run mkdocs build --strict` (the PRDs are not read by MkDocs; the gate
  protects the rest of the change).
- A link and citation check over `prds/tui-ux-review/` and `prds/README.md`:
  every relative link resolves, and every `path:line` cited exists at the
  commit this series is written against.
- Reproduce any VERIFIED item by running section 2's environment with the steps
  in the item's PRD.

## 8. Traceability

The series reads against TUX-01 to TUX-10 (shipped), PRD-277 (live retry line),
PRD-278 (effort indicator), PRD-279 (resumability), AGX-11 (render pipeline) and
AGX-13 (keymap and accessibility). Where a TUX PRD promised something this review
did not see (TUX-08's transient notice on the status line, TUX-06's replay
divider), the UXR PRD says so and cites the promise.
