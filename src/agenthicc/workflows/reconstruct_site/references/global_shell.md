# Global shell phase

## Purpose and scope

Implement the shared outer frame before route-specific pages: root layout, header, navigation, footer, global container, typography, theme, responsive navigation, and global loading/error handling. The shell should be visually close to the reference before individual pages are implemented.

## Prompt and handoff

The initial task enumerates those shell elements. The system prompt reiterates them and sets the reference-fidelity goal. Use the existing target workspace and session access policy; the workflow's stable contract says not to construct a second workspace or unrestricted sandbox and to ask a focused user question when required information is materially ambiguous.

## Transition and acceptance

Call `confirm_global_shell(summary)` when the shell is implemented. An empty summary is rejected; a nonempty summary records the transition. The summary should describe the root layout, navigation/footer, shared layout and typography/theme, responsive navigation, and global loading/error behavior. Only a successful tool call advances to `component_system`; prose alone does not.

The runtime permits at most five attempts, with up to 30 turns per run, in Yolo mode. If no transition tool call succeeds within the bound, the runner fails with `global_shell phase never called confirm_global_shell()`.

## Profile membership and artifacts

The plan declares the `global_shell` artifact kind, 30 max turns, and includes the phase in static, application, and production profiles. A custom profile must select it explicitly in the authoritative order. The runner stores the submitted summary in `ctx.artifacts["global_shell"]` and writes workflow evidence/receipt; this does not assert an additional generated file path.

## Failure and recovery

The default retry edge is this phase. Later visual or other validation can request controlled re-entry to `global_shell` when active; downstream evidence is invalidated according to the plan. Empty summaries do not transition, and exhausting attempts without a tool call ends in `FAILED`. The tool is a handoff signal, not an automatic screenshot comparison or build verification.
