---
title: "PRD-277: Fold Provider Retries into One Live, Animated Line"
status: Implemented
version: 1.0.0
created: 2026-11-29
scope: "how the TUI shows provider and transport retries while they happen and after they end: one updating line per retry episode in place of one transcript row per attempt"
related_prds:
  - PRD-126 # Transport retry
  - PRD-182 # Provider step recovery
  - TUX-08 # Failure kinds and copy
  - TUX-10 # Live status and the retry notice
  - PRD-274 # Say why a workflow stopped
tags:
  - tui
  - retries
  - transcript
---

# PRD-277 — One live line for retries

## 1. The report

A turn that hit an OpenAI rate limit produced this in the transcript, repeated
ten times:

```
 ! Network issue · retry 7/10 in 76.8s
   Rate limit reached · HTTP 429
   You

 · ⟳ Provider step failed; retrying (1/10)…
 · ⟳ Provider step failed; retrying (2/10)…
   … eight more …
 · ⟳ Provider step failed; retrying (10/10)…
```

and then:

```
 ✗ Rate limited by openai; retried 10 times.
   Wait a moment, then send the message again.
```

That is roughly 24 lines per outer attempt including blank lines, about 240 for
the whole episode, to say one thing: "rate limited, still trying".

## 2. Why it looks like this

Two retry loops are nested, and each writes a permanent transcript row per
attempt.

| Loop | Owner | What it writes | Where |
|---|---|---|---|
| Inner: provider step retry | lauren-ai signals `AgentStepRetryScheduled` | A `system` event, "⟳ Provider step failed; retrying (k/N)…" | `runners/agent_turn.py`, the step-signal handler |
| Outer: transport retry with backoff | agenthicc | A `transport_retry` event, rendered as a three-line warning notice and a blank line | `AgentTurnRunner._emit_retry`; `_render_transport_retry` in `tui/workspace/appender.py` |

Ten outer attempts, each containing ten inner retries, is 110 events.

Four further defects are visible in the same paste:

| Defect | Evidence |
|---|---|
| A rate limit is headed "Network issue" | The renderer's default heading is the literal "Network issue"; the body then says "Rate limit reached · HTTP 429" |
| The detail line is a fragment | "You", evidently the first word of the provider's message, cut off |
| The final count is wrong by a factor of ten | "retried 10 times": only the outer counter (`_transport_retries`) feeds the final copy; about 100 provider calls were made |
| A live line already exists and does not replace the rows | `ConversationStore.retry` (a `RetryNotice`) drives "Retrying (2/5) in 8s" in the status line (TUX-10), and `begin_retry` sets it, but the permanent rows are still written beside it |

So the building block for a live line is already there. The transcript rows were
never removed when it was added.

## 3. Proposal

### 3.1 One retry episode, one line

A **retry episode** starts at the first failed attempt of a provider step and
ends when the step succeeds, fails for good, or is cancelled. While it lasts,
the transcript shows exactly one line, updated in place and animated:

```
 ⟳ Rate limited by openai (HTTP 429) · attempt 7 of 10 · next try in 1m 12s
```

- A spinner glyph animates while a request is in flight; a countdown ticks
  while waiting. Both use the frame scheduler the live region already has; no
  new timer thread.
- The inner loop is folded into the same line as a compact count:
  `· 4 quick retries` while they happen. It never produces rows of its own.
- The line lives in the live region above the composer, where the working
  indicator already is, so nothing scrolls while it updates.

### 3.2 One permanent row when the episode ends

| Outcome | Row left in the transcript |
|---|---|
| Recovered | `⟳ Rate limited by openai · recovered after 3 retries (2m 41s)` |
| Gave up | The existing failure block, with a correct count: "Rate limited by openai; gave up after 10 attempts over 17m 15s (100 requests)." and the existing advice line |
| Cancelled by the user | `⟳ Rate limited by openai · stopped by you after 4 retries` |

So an episode costs one line while live and one line after, instead of about
240.

### 3.3 Say what it is

The heading comes from the failure kind (`runners/failure_kinds.py`), which
already distinguishes a rate limit, a network error, a timeout, an overloaded
provider and a rejected request. "Network issue" is used only for a network
error.

The provider's message is shown whole or not at all: bounded to one line with an
ellipsis, never cut to a single word.

### 3.4 Details on demand

Every attempt is still recorded: the events keep being written to the session
log and the kernel event stream (`TransportRetryScheduled`,
`ProviderRecoveryRetryScheduled`), so debugging, the session export and the
agents hub lose nothing. What changes is rendering:

- The scroll buffer renders an episode as its summary row.
- Expanding the row (the existing details toggle, `/details`) lists each
  attempt with its time, status and delay.
- A replay of the session shows the summary row, not the animation.

### 3.5 Every surface that shows retries

| Surface | Change |
|---|---|
| Scroll buffer (`tui/workspace/appender.py`) | Summary row per episode; attempts on expansion |
| Live region (`tui/workspace/components.py`) | The one animated line, replacing today's short "Retrying (2/5) in 8s" |
| Agents hub detail and peek | The same summary row; a running session's row shows the live state |
| Fullscreen transcript view | The same summary row |
| Headless and background output | Unchanged: they emit the events as JSON and have no animation |
| Subagent workers | A worker's retries appear on its own panel row, not in the parent's transcript |

### 3.6 No colour, no animation, narrow terminals

- Without animation (a non-interactive terminal, reduced-motion setting): the
  line updates only when the attempt number changes; no spinner.
- Without Unicode: an ASCII marker.
- Narrow terminals drop fields from the right: the countdown stays, the provider
  name goes first.

## 4. What does not change

- Retry behaviour: how many attempts, the backoff, what is retryable.
- The events and their payloads.
- The final failure's advice text.

## 5. Acceptance criteria

1. The episode in section 1, replayed from its recorded events, renders as one
   summary row plus the failure block. No "Provider step failed" rows and no
   repeated notices.
2. While an episode is live, the transcript does not grow; one line updates.
3. A 429 is headed as a rate limit on every surface. "Network issue" appears
   only for a network error.
4. The final count states attempts and total requests, and both match the
   events.
5. No provider message is truncated to a fragment.
6. Expanding the summary row lists every attempt.
7. The session log, the kernel events and the session export contain every
   attempt, exactly as today.
8. With animation unavailable, the line still updates per attempt and stays one
   line.
9. Cancelling during a wait leaves the "stopped by you" row.
10. A subagent worker's retries do not add rows to the parent's transcript.

## 6. Decisions for the owner

| Decision | Options | Recommendation |
|---|---|---|
| Where the live line sits | Live region above the composer; or a transcript row rewritten in place | Live region. Rewriting scrollback is fragile across terminals |
| Keep a row for a retry that recovers at once? | Always; or only when the episode lasted more than a few seconds or more than one attempt | Only then. A single instant retry is noise |
| Show the inner quick-retry count? | Show; or hide entirely | Show as a small count; it explains why an attempt takes long |
| Apply the same folding to other repeated notices (for example compaction status)? | Now; or retries first | Retries first; the same component can be reused after |

## 7. Risks

| Risk | Mitigation |
|---|---|
| A long silent wait looks like a hang | The countdown and spinner move; the line names the wait |
| Losing per-attempt detail that helped debugging | Events unchanged; expansion and the session log keep every attempt |
| Old sessions replay with the old rows | Folding is done at render time from the events, so old logs fold too |
| Two episodes at once (main agent and a worker) | One line per owner; workers render on their panel row |

## 8. Not verified

- The numbers in section 1 are counted from the pasted transcript, which starts
  at attempt 7; "about 240 lines" assumes the first six attempts looked the same.
- Why the detail was cut to "You" was not traced; the cause is inferred from the
  text.
- That the inner retries are lauren-ai's and number ten per outer attempt is read
  from the signal handler and the paste, not from a run.
- No prototype was built, and nothing was measured for render cost.

## 9. Implementation record

Shipped as 1.0.0. Every acceptance criterion is met; section 9.5 lists the
places where what shipped differs from the proposal, and section 9.6 what was
not shipped.

### 9.1 How it is built

The events are the record and are untouched. One pure module,
`tui/retry_episode.py`, decides how a run of them is shown, and every surface
goes through it:

| Piece | Where |
|---|---|
| `RetryFolder`, `fold_retry_events`, `RetryEpisode`, `RetryAttempt`, `RetryCause`; `closing_outcome` (what ends an episode); the copy: `retry_heading`, `retry_state_text`, `summary_text`, `gave_up_phrase`, `attempt_lines`, `provider_message`, `live_forms`, `retry_announcement` | `tui/retry_episode.py` (new) |
| `status_failure_kind`, the HTTP status table shared by the final failure and a retry's heading; `failure_copy(gave_up=…)` replaces `failure_copy(retries=…)` | `runners/failure_kinds.py` |
| `RetryNotice` carries cause, provider, status, attempt, quick retries, seconds left and the time the attempt's request was scheduled for; `begin_retry(…, cause=, provider=, status_code=)`, `begin_step_retry`, `end_retry`; the notice lasts until the provider answers | `tui/conversation_store.py` |
| `retry_row`, drawn by `running_rows`; the `retry` glyph (`⟳`, ASCII `~`) | `tui/workspace/running_rows.py`, `tui/theme.py` |
| The scrollback folds in `_render_one`; `@register_renderer("retry_episode")`; the renderers of `network_retry` and `provider_recovery_retry` are deleted; a mounted appender settles the episode when the live line goes | `tui/workspace/appender.py` |
| The status line reads `Retrying`; `retry_text` and `_retrying` are deleted | `tui/workspace/components.py`, `tui/activity.py` |
| The screen reader hears each attempt once | `tui/workspace/announcer.py` |
| The turn starts the live line from the event it records, counts provider-step retries on it, ends it at the reply's first chunk, and folds its own events for the final failure's count; the provider's message is taken whole | `runners/agent_turn.py` |
| One log item per episode (`LogIndex.episode_ends`, `LogIndex.revision`); the folded event, expansion, copy and search of that item; `load_transcript_span` | `tui/transcript/log.py`, `tui/transcript/sources.py`, `tui/transcript/text.py`, `tui/transcript/view.py`, `tui/runtime/session_log.py` |
| The fullscreen pane leaves a running episode to the live line and prints an episode that began before the pane when it is left | `tui/transcript/fullscreen.py`, `tui/workspace/workspace.py` |
| The agents hub: the transcript's episode line, the peek's `retry` line, the Activity column of a running session | `tui/workspace/agents_hub/detail.py`, `tui/workspace/agents_hub/render.py`, `background/worker.py` |
| A worker's retry on its own panel row | `subagents/pool.py` |

### 9.2 The decisions of section 6

| Decision | Shipped |
|---|---|
| Where the live line sits | The live region, in `running_rows`, between the compaction row and the running tool calls |
| A row for a retry that recovers at once | No row for one retry that worked in under 5 s (`MIN_ROW_SECONDS`); any failed, stopped or unfinished episode keeps its row |
| The inner quick-retry count | Shown on the live line (`4 quick retries`) and per attempt on expansion |
| Other repeated notices | Not folded; retries only |

### 9.3 Acceptance criteria

| # | Proof |
|---|---|
| 1 | `test_a_replay_of_the_reported_episode_is_one_row_and_the_failure_block` (scrollback), `test_the_view_shows_the_reported_episode_as_one_row_and_the_failure` (transcript view), `test_the_hub_transcript_shows_the_episode_as_one_line` |
| 2 | `test_an_episode_is_one_line_that_updates_and_then_one_row`: a real `Workspace` on a pyte screen, seven attempts, one live row, nothing added above it |
| 3 | `test_the_cause_comes_from_the_status_then_the_reason`, `test_network_issue_heads_a_network_error_and_nothing_else`; the replay tests assert `Network issue` is absent for a 429 |
| 4 | `test_a_turn_that_gives_up_states_the_attempts_and_requests_of_its_events`: a real `AgentTurnRunner._stream`, the message compared with the fold of the events it recorded; `test_a_failure_after_an_answer_counts_its_own_episode_in_the_row_and_the_block` |
| 5 | `test_the_providers_message_is_taken_whole`, `test_a_message_is_shown_whole_or_not_at_all` |
| 6 | `test_enter_on_the_episode_lists_every_attempt_and_enter_again_folds_it`, `test_the_verbose_level_lists_the_attempts_under_the_row` |
| 7 | `test_a_transport_retry_records_the_same_event_and_starts_the_live_line`, `test_a_rejected_request_retry_records_the_same_event`, `test_a_step_retry_records_the_same_system_text_and_counts_on_the_live_line`, `test_the_kernel_still_receives_one_event_for_each_retry` |
| 8 | `test_with_reduced_motion_nothing_is_written_between_attempts` (the terminal receives no bytes between attempts), `test_without_animation_the_line_changes_only_with_the_attempt` |
| 9 | `test_stopping_the_turn_leaves_the_stopped_by_you_row`, `test_cancelling_leaves_the_stopped_by_you_row_before_the_turns_closing_row` |
| 10 | `tests/integration/test_subagent_worker_retry_prd277.py`: a real pool and runner, a transport that fails the worker's first request with a 429 |

### 9.4 Tests

- `tests/unit/test_retry_episode.py`: folding, causes, copy, the scrollback, the
  live line, the store and the announcer.
- `tests/unit/test_retry_episode_surfaces.py`: the log index, the transcript
  view, the fullscreen pane and its exit transcript, the agents hub, the
  worker's row, the events the producer records, and two whole turns.
- `tests/unit/test_retry_live_block.py`: a `Workspace` drawing to a pyte
  screen.
- `tests/integration/test_subagent_worker_retry_prd277.py`.
- `tests/unit/test_renderer_coverage.py` and
  `tests/fixtures/tux06/snapshots/retry_episode.txt` replace the snapshots of
  `network_retry` and `provider_recovery_retry`.
- Replaced: `tests/unit/test_network_retry_ui.py` (deleted; it asserted the
  per-attempt notices), the retry cases of `tests/unit/test_notice.py`,
  `tests/unit/test_status_line_motion.py` and `tests/unit/test_failure_kinds.py`.
- Changed: `test_hosted_pool_keeps_the_retry_budget_during_handoff` told the
  worker's retry call from the main agent's by its having no `on_retry`. The
  worker's call now has one, so the test tells them apart by
  `checkpoint_provider` and chains the worker's callback.

Mutations, each made in the source and caught by the named test:

| Mutation | Failing test |
|---|---|
| The scrollback renders events without folding | `test_a_replay_of_the_reported_episode_is_one_row_and_the_failure_block` |
| A 429 is classified by the provider's wording | `test_the_cause_comes_from_the_status_then_the_reason` |
| The live line ends with its countdown | `test_the_notice_counts_down_then_stays_until_the_provider_answers` |
| Every recovered episode leaves a row | `test_one_instant_retry_that_worked_leaves_no_row` |
| A one-word provider message is shown | `test_a_message_is_shown_whole_or_not_at_all` |
| The provider's message stops at the first quote character | `test_the_providers_message_is_taken_whole` |
| The reply's first chunk does not end the episode | `test_a_failure_after_an_answer_counts_its_own_episode_in_the_row_and_the_block` |
| The turn's own count is not settled by an answer | the same test |
| The final failure counts nothing | `test_a_turn_that_gives_up_states_the_attempts_and_requests_of_its_events` |
| The log index keeps one item per retry line | `test_the_log_index_makes_one_item_of_the_whole_episode` |
| The agents hub does not fold | `test_the_hub_transcript_shows_the_episode_as_one_line` |
| A worker's retry is not written on its row | `tests/integration/test_subagent_worker_retry_prd277.py` |
| Quick retries change the line without animation | `test_with_reduced_motion_nothing_is_written_between_attempts` |
| The fullscreen pane prints a row for a running episode | `test_the_fullscreen_layout_asks_for_no_running_episode_row` |
| A stopped turn is read as a recovery | `test_stopping_the_turn_leaves_the_stopped_by_you_row` |

### 9.5 Differences from the proposal

| Proposal | Shipped | Why |
|---|---|---|
| The gave-up outcome leaves the failure block alone (3.2) | A summary row, then the failure block, as acceptance criterion 1 asks | A log written before this change stores `retried 10 times` in its failure, and events are not rewritten. The row above it states the attempts and requests, so an old log shows the right count too |
| `(100 requests)` | `(121 requests)` when each of the eleven tries makes ten quick retries | Counted from the events: the first request and one for each retry of either loop. Eleven tries of eleven requests each is 121; 100 leaves out the first request of each try and the whole last try. The count is exact for the events recorded, whatever their number |
| A recovered row names the provider | It does in a live session. A log replayed from disk does not name it for a recovered or stopped episode | The retry events do not store the provider; only a failed turn's `error` event does, and the events are not changed |
| Without animation the line updates when the attempt changes | It also leaves out the quick-retry count and shows the time of the attempt's request instead of a countdown | A count that changes inside an attempt, or a stale countdown, would break "only when the attempt number changes" |
| A recovered row appears when the episode ends | In the scroll buffer, at the reply's first chunk. In the transcript view and the fullscreen pane, when the reply's first event is in the log | Those two read the log, and the log holds no event for "the provider answered" |
| Expansion through `/details` | `/details verbose` lists the attempts under rows printed after it is set; Enter in the transcript view expands any episode | Rows already printed are never re-rendered (the scrollback is append-only) |

### 9.6 Not shipped

| Item | Reason |
|---|---|
| The cause of an episode made only of provider-step retries | lauren-ai's signal carries an exception class name and the durable event stores no cause. The line reads `Request to openai failed`; a failed turn's `error` event supplies the cause afterwards |
| A provider name on recovered episodes of old logs | The stored events do not have it |
| Folding other repeated notices, such as compaction status | Section 6: retries first |
| A row for an unfinished episode right after a resumed session's replay | The same replay path serves attaching to a session that is still retrying, where closing the episode would be wrong. The row is printed at the next message (`ended after N retries`) or when the session closes |

### 9.7 Not verified

- No run against a real provider and no run in a real terminal. The live line
  was drawn by a real `Workspace` into a pyte screen; the retries were driven by
  fakes and by lauren-ai's mock transport.
- Render cost was not measured beyond one comparison: the cached frame of the
  fullscreen pane over a 10,000-event log has the same p95 on `origin/main` and
  on this branch on the development host.
- The session export and headless output were not exercised by a new test.
  Their code is unchanged, and the events they read are asserted to be
  unchanged.
- "About 240 lines" in section 1 remains the PRD's own estimate.
