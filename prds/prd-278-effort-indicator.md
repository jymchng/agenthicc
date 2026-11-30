---
title: "PRD-278: Show the Reasoning Effort in the Status Line When One Is in Force"
status: Implemented
version: 1.0.0
created: 2026-11-29
scope: "a visible indicator of the session's resolved reasoning effort on the TUI surfaces that already show the model, shown only when an effort other than none is in force"
related_prds:
  - PRD-267 # --effort, /effort, and the ordered effort ladder
  - TUX-02 # Status line
  - PRD-256 # Compact status and usage strip
tags:
  - tui
  - reasoning-effort
  - status-line
---

# PRD-278 — An effort indicator

## 1. The problem

PRD-267 gave a session a reasoning effort from three sources (`--effort`,
`/effort`, `[execution] effort`). Nothing on screen shows which is in force.

| Fact | Evidence |
|---|---|
| The effort is tracked per session | `EffortState` on `SessionContext.effort`; `resolution()` returns the value and its source (`effort.py`) |
| No TUI surface displays it | A search of `src/agenthicc/tui/` for `effort` finds only the agents hub's launch form field. The status line (`tui/workspace/components.py`) and the welcome banner show the model, not the effort |
| The only way to see it | Run `/effort` with no argument, which prints "high (from --effort)" or "not set (the provider's own default applies)" |

Effort changes cost and latency by a large factor. A session left on `max` from
an earlier `/effort` call looks identical to one on the default.

## 2. Two meanings of "none"

The request is "show it if it is not none". There are two states that could be
called none, and they are different:

| State | Stored value | What the provider receives |
|---|---|---|
| Not set | empty | Nothing: the provider's own default applies |
| Explicitly `none` | `none`, the lowest rung of the ladder | An instruction to use no reasoning effort |

**Proposal: hide the indicator in both.** Neither is a setting the user needs
reminding of while working. Section 6 asks you to confirm, because a case can be
made that an explicit `none` deserves a mark (it is a deliberate downgrade).

## 3. Proposal

### 3.1 Where

Next to the model, on every surface that already shows the model:

| Surface | Today | With an effort of `high` |
|---|---|---|
| Status line | `● Idle · opus-4.8 · ctx 12% ▰▱▱▱▱` | `● Idle · opus-4.8 · high · ctx 12% ▰▱▱▱▱` |
| Welcome banner | `opus-4.8 · anthropic · Safe mode` | `opus-4.8 · high · anthropic · Safe mode` |
| Screen-reader status text | "Idle. Opus 4.8. Context 12 percent." | "Idle. Opus 4.8. Effort high. Context 12 percent." |
| Agents hub row and detail for a session | model only | model and effort |

Placed after the model because effort qualifies the model, and so that the two
are dropped together or kept together when the line is narrow.

### 3.2 What it shows

- The resolved value, in its ladder spelling: `minimal`, `low`, `medium`,
  `high`, `xhigh`, `max`.
- A custom effort (`custom:<string>`) shows the string, bounded, with a marker
  that it is custom.
- Nothing when the effort is not set or is `none` (section 2).

Colour by rank, using existing theme tokens and no new ones: muted for
`minimal` to `medium`, the warning tone for `xhigh` and `max`, since those are
the settings that surprise a bill. The text always carries the value, so it
reads without colour.

The source (`--effort`, session, config) is not shown in the status line; it is
one `/effort` away and would crowd the line. The agents hub detail, which has
room, shows it.

### 3.3 It is live

The indicator reads a reactive signal that is set from `EffortState.resolution()`
at session start and whenever `/effort` changes it, including `/effort save`.
Changing the effort updates the status line on the next frame, with no restart
and no extra turn. The first-prompt import budget is unaffected: `effort.py`
imports nothing else from the package.

### 3.4 Narrow terminals

The status line already drops fields by priority when it does not fit. Effort
is dropped before the model and after the context meter, so a narrow line still
shows which model is running.

### 3.5 Subagents and workflows

- A subagent worker can run at a different effort from the session (a role's
  own effort, or a per-call override). Its panel row shows the worker's effort
  under the same rule. The session's indicator does not change while workers
  run.
- A workflow phase that sets its own effort shows that effort while the phase is
  active. This PRD covers it only if phases can override effort today; that was
  not checked (section 8).

## 4. What does not change

- How effort is resolved, stored, validated or sent to the provider.
- `/effort` and its output.
- Headless output.

## 5. Acceptance criteria

1. With `--effort high`, the status line, the welcome banner and the
   screen-reader text show `high` next to the model.
2. With no effort set, none of them shows anything about effort, and the status
   line is byte-identical to today's.
3. With an explicit `none`, the indicator is hidden (subject to section 6).
4. `/effort max` changes the indicator without a restart; `/effort` back to
   unset removes it.
5. A custom effort shows its string, bounded, and is marked as custom.
6. `xhigh` and `max` use the warning tone; the value is readable with colour
   disabled.
7. On a terminal too narrow for the whole line, effort is dropped before the
   model.
8. A subagent worker running at a different effort shows its own value on its
   row.

## 6. Decisions for the owner

| Decision | Options | Recommendation |
|---|---|---|
| Explicit `none` | Hide, like unset; or show `none` | Hide, as you asked. Revisit if a deliberate `none` is ever mistaken for the default |
| Show the source in the status line? | No; or a short suffix | No. `/effort` and the hub detail have it |
| Warning tone for `xhigh` and `max`? | Yes; or always muted | Yes |
| Also show it in the terminal window title or the transcript's turn header? | No; or yes | No. One place per surface |

## 7. Risks

| Risk | Mitigation |
|---|---|
| The status line gets crowded | One short word, dropped early when narrow |
| The indicator shows the session's effort while a turn actually ran at another (a workflow or agent definition override) | Show the effort the active turn resolved, which is what `resolution()` already feeds the turn; verify during implementation |
| Snapshot tests of the status line change | Only when an effort is set; criterion 2 keeps the unset case identical |

## 8. Not verified

- Whether a workflow phase or a primary agent definition can override the
  session's effort for a turn. If either can, the indicator should show the
  turn's effective effort, and that path needs reading before implementation.
- Which agents hub rows carry enough information to show a session's effort
  today; the launch form stores one, the session record was not checked.
- No mock-up was rendered; the example lines are written by hand from the
  current status line format.

## 9. Implementation record

Shipped as 1.0.0 on the status line, the welcome banner and the screen-reader
status. The owner accepted the recommendations of section 6 (2026-11-29).

| Piece | Where |
|---|---|
| `effort_indicator`, `effort_is_costly` | `effort.py` |
| The reactive `effort` signal | `tui/conversation_store.py` |
| Set at session start and by `set_effort` | `runners/tui_session.py` |
| The status segment (priority 4, after the model) and the spoken sentence | `tui/workspace/components.py` |
| The banner field | `tui/welcome.py` |

Tests: `tests/unit/test_effort_indicator.py` covers criteria 1 to 7.

Not shipped, with the reason:

| Criterion | State |
|---|---|
| 8, a subagent worker's own effort on its panel row | Not done. A worker's row state carries no effort today; adding it changes the subagent event contract and belongs with the subagent work (SUBAGENT-20) |
| Agents hub row and detail (section 3.1) | Not done. A background session record stores only the `--effort` flag it was launched with, not its resolved effort, so the hub cannot show a truthful value yet |
| The turn's effective effort when an agent definition or phase overrides it (section 8) | Still not verified. The indicator shows the session's resolved effort |
