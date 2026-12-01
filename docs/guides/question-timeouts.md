# Interactive question timeouts

`ask_user` has a bounded wait so an unattended session cannot suspend an agent
turn forever. The default is 300 seconds (five minutes):

```toml
[tools]
question_timeout_s = 300.0
```

The setting can be overridden for one invocation:

```bash
agenthicc --set tools.question_timeout_s=180
```

Values must be finite and greater than zero. An unbounded value is not
supported anywhere: neither for the foreground overlay nor for a background
session. Background sessions have their own deadline,
`[background] question_timeout_s`, which also defaults to 300 seconds and also
refuses `0` (see
[Background sessions](background-sessions.md#questions-wait-for-you)). This
timeout is independent of provider, agent-turn, HTTP, browser, and plugin
execution timeouts.

## The recommended option

The agent can mark one option of each question as the one it recommends:

```json
{
  "id": "language",
  "text": "Which language should we use?",
  "options": ["Go", "Python", "Rust"],
  "recommended": "Python"
}
```

`recommended` is optional and must be copied exactly from that question's
`options`; anything else is refused before the question is shown. In the
dialog and in the agents hub the option reads `Python (recommended)` and starts
highlighted, so Enter accepts it. The agent receives the option as it wrote it,
without the mark.

## What happens at the deadline

The shared `ApprovalService` owns the request deadline. The questions dialog
states it once, as its muted reason line, with no ticking countdown (TUX-07):
"Answer within 5 min.", or "Answer within 5 min, or the agent uses its
recommended options." when a question carries a recommendation. When the
deadline expires, the dialog closes, the pending request is cleared, and
`ask_user` returns a structured result:

```json
{
  "timed_out": true,
  "decision_required": false,
  "recommended_answers": {"language": "Python"},
  "unanswered": [],
  "request_id": "stable-request-id",
  "timeout_s": 300.0,
  "repeated_timeout": false,
  "message": "The user did not answer before the configured deadline. Continue with your recommended answers, given in `recommended_answers`. Tell the user which answers you assumed, and do not ask the same question again solely because it timed out."
}
```

`recommended_answers` maps each question that had a recommendation to it.
`unanswered` lists the questions that had none; `decision_required` is true
exactly when that list is not empty, and for those the agent makes the safest
best-effort decision from the conversation, as before. With no recommendation
at all, `recommended_answers` is empty and the message asks for that decision.

The runtime never invents an answer or treats a timeout as permission: the
recommendations are the agent's own, written before it asked, the result says
`timed_out`, and the agent must tell the person what it assumed. If no safe
decision is possible, it uses the workflow's normal rejection or failure path.
A timeout is not a workflow phase transition.

## Cancellation, races, and resume

Esc, Ctrl-C, `/stop`, and session shutdown remain cancellation outcomes and do
not trigger the fallback decision. A response committed before the deadline
wins; a late response is rejected by request identity and cannot answer a later
question. Repeating the same question after it timed out in the same turn
returns a bounded repeated-timeout result instead of opening another wait.

Question lifecycle events (`question_wait_started`, `question_answered`,
`question_timed_out`, `question_cancelled`, and `question_wait_failed`) contain
only bounded identifiers, counts, deadlines, and outcomes. They do not contain
question text, answers, tool arguments, secrets, or provider output. On resume,
an unfinished wait is reconciled from its persisted deadline before the next
question dispatch; completed workflow phase/checkpoint state remains the source
of truth and is not reset to `INIT`.

Background sessions use the same deadline and result, and reject input after
expiry (the operator can still send late answers, which arrive as a message).
Headless mode returns its existing non-interactive cancellation result instead
of waiting for a UI that does not exist. Generated workflows inherit this
contract and must handle `timed_out=true` with an explicit assumption; they must
not implement a second question timer or bypass ordinary capability, workspace,
network, browser, MCP, or plugin policy.
