# Docs verification

## Purpose and scope
This document is the phase-specific verification brief for `verify_docs` in `reconstruct_site`. The verifier reviews the immediately preceding production phase and its artifacts in the existing project workspace. Inspect the actual files and project conventions; do not infer success from the implementation phase's handoff or from a claim in conversation. Use only the parent workflow's configured workspace scope and access policy. Do not invent credentials, deployment settings, or services. If information is missing or materially ambiguous, ask through the existing `ask_user` tool; if a check cannot run, record the limitation rather than presenting it as passed.

## Exact prompt checklist
The phase's exact first-turn verification checklist is:

> Audit the docs: enumerate source/config/infra files, compare against docs, find undocumented systems, outdated commands, incorrect paths, missing env vars, missing scripts, missing deployment config; verify commands and paths exist; check contradictions; re-read as a new developer.

Work through every item explicitly. Inspect relevant source/configuration and documentation, then run safe, relevant project commands where available. Record command lines, outcomes, and unavailable checks in the project's appropriate Markdown/documentation handoff before submitting a verdict. Distinguish an inspected configuration from a successfully executed build, migration, container, script, or deployment check. Never expose secret values in notes or tool arguments. A deployment provider or local daemon that is unavailable is a limitation, not evidence of compatibility.

## Verdict tools and argument validation
Pass using `docs_verified(summary)`. Its `summary` argument must be a string containing non-whitespace text; an empty or whitespace-only summary is rejected by the tool and does not advance the phase. The tool records the submitted summary and transitions to the next production phase. Reject using `docs_rejected(issues)` with `issues` as a list of concrete problem strings. The list must be non-empty; an empty list is rejected and does not advance. Explain each failure specifically enough to support a correction, including affected path/command and observed result where possible. These transition tools are the only verdict mechanism: prose, documentation alone, or a tool call that fails validation does not change phase.

## Rejection and retry behavior
A successful rejection call stores the listed issues as medium-severity known issues, marks this verifier rejected, and retries this same verifier phase. It does not automatically return to the implementation phase and does not itself edit, repair, or revert files. The retry prompt asks for a verdict; use the recorded findings and inspect current state before deciding. If implementation changes are required, do not claim them as completed by the verifier: report the blocker through the supported workflow/session path and follow the actual phase routing rather than assuming rejection triggers implementation. The verifier is attempted at most five times. If no valid verdict tool call is made within the attempts, the phase fails; ordinary prose is not a fallback verdict.

## What the verifier does not prove
The transition tools validate only that `summary` is non-empty or `issues` is a non-empty list. They do not read project files, execute commands, inspect the truth of claims, validate Markdown, ensure issue entries themselves are non-empty, or independently certify production readiness. A successful tool call records the phase status and handoff, not substantive evidence. The verifier agent must perform the checklist, preserve detailed evidence in project files, and state precisely what was and was not checked. Passing this phase is not a guarantee of deployment success, security, or correctness beyond the observed checks.
