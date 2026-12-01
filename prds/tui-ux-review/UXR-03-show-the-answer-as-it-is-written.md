---
title: "UXR-03: Show the answer as it is written"
status: Implemented
version: 1.0.0
date: 2026-11-30
scope: "the assistant's text while a turn is running: incremental display in the live block and scrollback, the state word that goes with it, and what an interrupted turn leaves on screen and in the log"
related_prds: [UXR-01, UXR-04, TUX-10, TUX-06, AGX-11, PRD-277, BEAU-2]
tags: [tui, streaming, rendering, interrupt]
---

# UXR-03: Show the answer as it is written

Priority P0. Evidence: 3 VERIFIED, 1 LEAD. Independent of the other UXR PRDs;
UXR-04 builds the interrupt wording on the partial answer this PRD keeps.

## 1. Problem and evidence

### 1.1 The answer appears only when the model has finished (VERIFIED)

Steps: scratch `HOME`; a scripted Anthropic-compatible server that streams text
deltas (one 20-character delta per second for 79 s, no newlines; a second
script streams 60 paragraphs of about 400 characters 50 ms apart, 3 s in
all); 110x30 and 120x42 tmux panes; send one prompt; capture every 1.5 s.

```text
 ✽ Thinking · 9s · opus-4.8 · workflow default · ≈↑0 ↓1.1k        ? shortcuts
 Esc pause · Ctrl+C cancel · ? shortcuts
   (no answer text on screen at 2 s, 4 s, 6 s, 9 s ... 49 s, 1 m 17 s)
```

When the stream ends, the whole answer is printed at once above the composer.
For the 3 s script the 60 paragraphs arrive as one dump. The long script
shows the cost: a user waits the whole generation, then reads it after it has
scrolled.

Source: `runners/agent_turn.py:3263-3321`. Each delta is appended to
`local_turn` and `_partial_stream_text`; the one `text` event reaches the
conversation store only at `chunk.stop_reason is not None` (`:3319-3321`), and
the appender prints events, not deltas. `docs/guides/tui.md` calls the state
"streaming with no tool: `Thinking`" and never promises incremental text, so
this is a design gap and not a regression.

### 1.2 "Thinking" is shown for the whole generation (VERIFIED)

During the captures above the state segment says `Thinking` the entire time,
including the 11 s stretch where `↓ 180 tokens` proves text is arriving. The
word is the same for a model that is reasoning silently and one that is
writing the answer.

### 1.3 An interrupted answer is thrown away on screen and in the history view (VERIFIED)

Steps: the 79 s script; press Esc at 12 s. The screen ends with

```text
✾ Interrupted after 13s | 6:46 PM
  └ nothing was changed
```

The 12 s of generated text is not shown. `/history` shows the same turn with
only the `Interrupted` row. `agent_turn.py` keeps `_partial_stream_text`
(`:3367-3369`) as a fragment for the model's memory, so the information exists;
the screen and the transcript never render it. The next turn starts from a
model that remembers saying something the user cannot see.

### 1.4 Streaming deltas are not rate-limited for a screen (LEAD)

Showing deltas naively would redraw per token. AGX-11's frame scheduler
coalesces redraws, but the code that decides *what* a partial answer looks like
(a half-written table, an unclosed code fence, a list item) does not exist.
Confirm with the proposed unit tests in section 8: feed a fenced block split at
every byte offset and check that no frame shows a broken fence.

## 2. Goals

1. Text appears as it is generated, at paragraph granularity at least.
2. The state word says what is happening: `Writing` while text flows,
   `Thinking` before the first delta and during reasoning.
3. An interrupted or failed answer keeps the text already shown, labelled, in
   the scrollback, the log and the replay.
4. No change to persisted event kinds except one flag.

## 3. Non-goals

- Token-by-token typing animation. Granularity is a completed line or block.
- Streaming of tool arguments (TUX-06 owns tool rows).
- Changing how the final answer is rendered once complete (BEAU-2/TUX-06).

## 4. Product contract

While a turn streams text:

- **Committed blocks** (everything up to the last blank line outside a code
  fence, or the last completed list item or table row) are printed to the
  scrollback once, with the final renderer.
- **The tail** (the incomplete block) is shown in the live block above the
  status line as at most 8 rows, plain, with `…` standing for any earlier rows
  of the same block. It is replaced as it grows.
- The state segment reads `Writing` plus the elapsed time and token count
  already in the line.
- When the model ends the message, the tail is committed in place; the `text`
  event is written once, as today, and renders only the part not yet printed.
- On Esc or Ctrl+C the committed blocks stay, the tail is committed, and a dim
  `(interrupted)` suffix ends it. The log gets one `text` event with
  `"interrupted": true` holding the partial text, rendered the same in the
  replay and `/history`.
- On a provider failure mid-stream the same rule applies with
  `(incomplete)`; the error notice follows.

## 5. Functional requirements

- FR-1. `ConversationStore` gains `streaming_text: Signal[StreamingAnswer | None]`
  (a frozen dataclass: turn id, committed character count, tail string). It is
  UI state only; it is never persisted.
- FR-2. `agent_turn.py` publishes each delta to the store through one method,
  coalesced to at most 20 updates per second, and clears it at stop reason,
  interrupt or failure.
- FR-3. A pure `split_committable(text) -> tuple[str, str]` decides the commit
  boundary: fenced code, `|` tables and list continuation never split inside a
  block; a block longer than 40 rows commits its first 32.
- FR-4. The appender prints each committed block once, keyed by turn id and
  character offset; the final `text` event prints only the unprinted remainder.
  A replayed log (no streaming state) prints the whole event, as now.
- FR-5. The status segment's `Thinking` becomes `Writing` when
  `streaming_text` is set and the tail has changed in the last 2 s
  (`tui/workspace/components.py`; the table in `docs/guides/tui.md`, "The state
  segment", is updated).
- FR-6. An interrupt writes the partial as a `text` event with
  `interrupted: true` before the `turn_complete` row. `turn_summary.py`
  (`interrupted`, `wrote`) is unchanged.
- FR-7. `screen_reader = true` commits whole paragraphs only and announces each
  once; no tail is drawn. `reduced_motion` draws the tail but not the state
  flower.
- FR-8. `[ui] stream_text = true` (default true) turns the feature off for a
  terminal that cannot afford it; off restores today's behaviour for that
  session only, and the setting is documented, not a second code path in the
  agent turn.

## 6. Non-functional requirements

- **First-prompt module budget.** The new component lives in
  `tui/workspace/streaming.py`, imported lazily when the first delta arrives.
  `tui.first_prompt.modules` (400, tolerance 0) must not move; the module is
  not on the first-prompt path.
- **Cost.** The tail renderer re-renders at most 8 rows. A 100 000-character
  answer must not make a frame slower than a 1 000-character one (benchmark in
  `scripts/benchmark_tui_render.py`; `tests/performance`).
- **Replay safety.** Nothing here changes how an existing log replays; the
  only new field is `interrupted` on `text`, ignored by older readers.
- **Types.** No `Any`; `StreamingAnswer` is a frozen dataclass.
- **Event loop.** Delta handling does no I/O and no Markdown parsing beyond
  `split_committable`, which is linear in the new text.

## 7. Acceptance criteria

1. With a transport that streams 60 paragraphs 50 ms apart, the pyte screen at
   t+1 s contains paragraph 1 and not paragraph 60, and the state segment says
   `Writing`.
2. A fenced block split at every byte offset never produces a frame with an
   unmatched fence in the scrollback.
3. Esc at t+2 s leaves the paragraphs shown so far, an `(interrupted)` suffix,
   and a `text` event with `interrupted: true`; `/history` and a resume show
   the same text.
4. The final scrollback has every paragraph exactly once for a completed turn
   (no duplicates from commit plus final event).
5. With `screen_reader = true` no partial tail is drawn and each paragraph is
   announced once.
6. A provider failure after 3 paragraphs keeps them and adds `(incomplete)`.
7. `tests/performance` frame-cost cases pass with a 100 000-character answer.

## 8. Test plan

- Unit: `tests/unit/test_streaming_split.py` (boundary table, fence, table,
  list, byte-offset sweep); `tests/unit/test_streaming_component.py` (tail
  rows, ellipsis, state word).
- Integration: `MockTransport` scripted with delayed deltas through
  `_run_agent_turn` into a real `ConversationStore` and appender.
- E2E: pyte harness from `tests/e2e/test_transcript_view_e2e.py`, with a fake
  clock, for criteria 1, 3, 6.
- Replay: a log written with `interrupted: true` replays and shows in
  `/history` (`tests/integration`).
- Performance: the 100 000-character case in `tests/performance`.

## 9. Rollout and compatibility

Behind `[ui] stream_text`, default on. A log written before this change replays
unchanged. A log written after it, read by an older build, shows the
interrupted partial as an ordinary answer (the flag is ignored), which is the
right degradation. Update `docs/guides/tui.md` (state table, Scrollback) and the
architecture page for the agent turn.

## 10. Files to change

`src/agenthicc/runners/agent_turn.py`, `tui/conversation_store.py`,
`tui/workspace/appender.py`, `tui/workspace/components.py`, new
`tui/workspace/streaming.py`, `tui/turn_summary.py` (read only), `config.py`
(`[ui] stream_text`), `docs/guides/tui.md`, `docs/guides/configuration.md`.

## 11. Risks

- Splitting Markdown at a block boundary can differ from rendering the whole
  text once (reference-style links, setext headings). Accept: render each block
  alone; the final replay renders the whole event.
- A terminal that does not honour synchronized output may flicker the tail.
  AGX-11's pipeline already handles this for the live block.

## 12. Traceability

TUX-10 §2.1 (state words), AGX-11 (frame scheduling), PRD-277 (live line
conventions), BEAU-2 (narrative blocks, superseded in part by TUX-06). Not
covered by any shipped PRD: `grep -rn "stream" docs/guides/tui.md` finds no
promise of incremental text.

## 13. Automated evidence

Implemented as written, with the deviations listed under the table.

| Criterion | Test coverage |
|---|---|
| 1. Paragraph 1 on screen, paragraph 60 not, state `Writing` | [E2E, pyte](../../tests/e2e/test_streaming_answer_e2e.py): 60 paragraphs 50 ms apart through `_run_agent_turn` into the real `Workspace`; [integration](../../tests/integration/test_streaming_answer.py): the scrollback, the state word and the `[ui] stream_text = false` baseline |
| 2. A fence split at every offset never shows an unmatched fence | [Unit](../../tests/unit/test_streaming_split.py): the byte-offset sweep over a document with fences, a table and lists; the boundary tables for fences, tables, lists, the 40/32 rule and its carry |
| 3. Esc keeps the paragraphs, `(interrupted)`, one `text` event with `interrupted: true`; `/history` and a resume show it | E2E (same file): screen, log, a fresh appender replaying the log, and the `/history` view; integration: one event before `turn_complete`; [unit](../../tests/unit/test_streaming_component.py): the replayed event and its suffix |
| 4. Every paragraph exactly once | Integration and E2E: 12 and 60 paragraphs counted on the scrollback and the screen; unit: the appender prints only the part after the committed blocks |
| 5. `screen_reader`: no tail, each paragraph once | Integration and E2E: no tail published or drawn, whole paragraphs only; unit: `paragraphs_only` splits |
| 6. A provider failure after 3 paragraphs keeps them and adds `(incomplete)` | Integration and E2E: the text event carries `incomplete: true`, the notice follows; a retried try keeps its text and the retry follows it |
| 7. Frame cost with a 100 000-character answer | [Performance](../../tests/performance/test_streaming_answer_cost.py) (paragraphs, one unbroken line, one code block) and `scripts/benchmark_tui_render.py` (`streaming_answer`) |
| First-prompt module budget | `_run_tui_probe`: 382 modules on `origin/main` and 382 with this change, same environment (`streaming.py` and `answer_tap.py` are imported on first use) |

### Deviations from the text

- **Where the deltas are taken (FR-2).** The PRD places the publication in
  `agent_turn.py`'s `chunk.delta` loop. lauren-ai's runner collects a whole
  provider step before it yields a chunk (`_collect_stream_attempt`), so that
  loop sees every delta of a step at once, at its end, and cannot show anything
  earlier. The deltas are taken by `runners/answer_tap.py`, a transport wrapper
  under the runner, where they still arrive one by one. The `text` event is still
  written by the loop at the stop reason.
- **The interrupt event (FR-6).** The `text` event with `interrupted: true` is
  written by the tap when a try ends without its message, not by the
  `_record_partial_fragment` path; that one keeps writing its `assistant_partial`
  diagnostic. Both flags are new on `text`: `interrupted` and, for a failure,
  `incomplete` (the PRD names the suffix `(incomplete)` but not how the log
  tells the two apart).
- **`[ui] stream_text = false` (FR-8).** Off, the runner is given no tap, so an
  interrupted answer also leaves no text event, as before the PRD; the setting
  is documented as restoring today's behaviour.
- **A try that is retried** writes its own flagged `text` event and the retry's
  text follows it from its start; `closing_outcome` does not treat a flagged
  `text` as the provider answering.
- **`Writing` window (FR-5).** Implemented as `ConversationStore.answer_flowing`,
  cleared by `tick` two seconds after the last publication.
- **Wrapped rows.** A long line counts as `ceil(len / 100)` rows for the 40/32
  rule, since the terminal's width is not known where the text is cut.
