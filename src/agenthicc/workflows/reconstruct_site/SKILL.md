---
name: reconstruct-site
version: 1.0.0
tags: [website, reconstruction, research, fidelity, responsive, playwright, nextjs]
description: >-
  Reconstruct a reference website as a broad, production-oriented application:
  choose a scope profile, conduct route/visual/interaction/asset/responsive research,
  pass the evidence gate, implement the site, and validate fidelity, accessibility,
  performance, and operational readiness.
---

# Skill: Reconstruct a Website

This skill is colocated with the runtime package for the built-in `reconstruct_site`
workflow. Its installable/discoverable copy is `skills/reconstruct-site/SKILL.md`.
Use this guide to operate or support the workflow: it covers comprehensive,
evidence-led reconstruction rather than a quick visual mock or a single copied
screen. The workflow builds a Next.js application and can include research,
implementation, quality validation, and production infrastructure and
operational deliverables.

## When to use this skill

Use `reconstruct_site` when the result needs broad route coverage, measured
visual fidelity, observed interactions and responsive behavior, and a
substantial implementation with audited quality. In the TUI, start it
explicitly:

```text
/workflow reconstruct_site
```

Then provide the reference URL and product intent when prompted. This workflow
is manual-only; an ordinary turn does not start it. The init phase also asks for
the target directory, constraints, desired routes, authentication requirement,
whether the reference is static, and whether to reproduce or mock its API. Ask
focused questions rather than guessing when these choices are unclear.

Choose a narrower workflow when appropriate:

- `copy_website`: close visual/structural parity for a known site, with a more
  focused study and implementation scope.
- `site_imitate`: use a reference as design inspiration for a different product
  or component plan.
- `reconstruct_site`: comprehensive research, implementation, quality checks,
  and optional production infrastructure.

## Choose and configure the scope

Profiles determine which phases run. Set a profile explicitly when its scope
matters; otherwise the runner infers `static` when init identifies a static
reference and `application` in other cases.

| Profile | Scope |
|---|---|
| `static` | Static-site reconstruction; omits application data and production infrastructure phases. |
| `application` | Interactive application including the data layer; no production infrastructure extension. |
| `production` | Application plus infrastructure, verification, package commands, scripts, and documentation phases. |
| `custom` | Explicit canonical subset; preserve phase order and required boundaries. |

Example project configuration:

```toml
[workflows.reconstruct_site]
profile = "application" # static | application | production | custom
max_reentries = 3

[workflows.reconstruct_site.phase_models]
recon = "fast-research-model"
visual_validation = "vision-model"

# Optional; defaults to mobile/tablet/desktop at 390x844, 768x1024, 1440x900.
[[workflows.reconstruct_site.viewports]]
viewport_id = "mobile"
width = 390
height = 844
touch = true
```

`custom_phases` accepts a comma-separated value or a list. Its entries must
follow the authoritative phase order and include `init`, `research_gate`, and
`final_validation`. Omitted phases are recorded as skipped with reasons. The
current graph is versioned, so consult `evidence_plan.py` rather than assuming
phase counts. A resumed run keeps the profile and plan recorded in its manifest;
configuration changes do not silently rewrite an existing run.

## Research before implementation

Do not start coding during discovery. First define the target and constraints,
then cover every in-scope route/surface, viewport, visual state, interaction,
responsive rule, and relevant asset. Record observations, measured values,
source references, uncertainty, and implementation consequences—not just
impressions. The default viewport matrix is mobile, tablet, and desktop.

Research phases and required Markdown handoffs, relative to the target directory:

| Phase | Required file | Transition tool |
|---|---|---|
| `init` | `research/initial_state/initial-state.md` | `submit_initial_state(...)` |
| `recon` | `research/reconnaissance/route-inventory.md` | `submit_route_inventory(summary)` |
| `visual_research` | `research/visual/visual-observations.md` | `submit_visual_spec(summary)` |
| `interaction_analysis` | `research/interaction/interaction-analysis.md` | `submit_interaction_inventory(summary)` |
| `content_assets` | `research/content_assets/asset-inventory.md` | `submit_asset_inventory(summary)` |
| `responsive_research` | `research/responsive/responsive-observations.md` | `submit_responsive_research(summary)` |
| `architecture` | `research/architecture/architecture.md` | `submit_architecture(summary)` |
| `design_system` | `research/design_system/design-system.md` | `submit_design_system(summary)` |

Write each full handoff with the ordinary workspace `write_file` tool before
calling its transition tool. Transition summaries are short indexes to the
work; the tools do **not** create, read, or validate the Markdown files. Add
more files in the phase research directory when necessary. Preserve clear
distinctions between observed facts, inferred behavior, and unknowns. Never
fabricate browser observations, screenshots, measurements, or assets.

### Research gate: a hard boundary

The `research_gate` reviews a coverage report and fidelity baseline. It must
approve a complete baseline before bootstrap begins, or explicitly approve a
degraded baseline with named unavailable coverage cells and a rationale. A
missing browser capability is recorded as degraded evidence; it does not
justify inventing screenshots. Resolve gaps by returning to research where
possible. Do not treat prose as approval: use the gate's provided tools, and
report limitations accurately.

## Implement in dependency order

After the gate, follow the active phase graph and use its transition tools to
advance; conversational claims alone never advance workflow state. At a high
level:

1. Bootstrap and verify a healthy Next.js project.
2. Build the global shell and shared component system from the researched
   architecture and design tokens.
3. Implement each discovered route in the dynamic `page` phase. Reconcile route
   completion against the inventory; the page phase re-enters per route.
4. Add the data layer for application/production scope, matching observed
   behavior and the chosen real-versus-mocked API constraint.
5. Implement responsive behavior against the same route and viewport matrix.
6. Run visual, interaction, accessibility, performance, and fidelity validation.
7. For `production`, complete the selected infrastructure and operational
   phases and their verification phases, then final validation.

When a check finds a real defect, use the validation rejection/re-entry tool
with a valid target phase and specific findings. Re-entry is bounded by
`max_reentries`; the runner marks affected downstream evidence stale so it is
recomputed, while preserving unrelated evidence. Do not claim a check passed
without its evidence.

## Evidence, resume, and artifacts

The run's durable evidence package is stored under the authorized workspace at:

```text
.agenthicc/reconstruct_site/<run-id>/
  manifest.json
  phases/<phase>/<attempt>/<kind>-<sha256-prefix>.<suffix>
```

Research observations, phase receipts, validation summaries, and browser
artifacts are content-addressed and recorded in the manifest. Checkpoints keep
compact references and hashes rather than embedding large research bodies. On
resume, the runner verifies artifact integrity; missing, unreadable, changed,
or malformed evidence is a recovery issue, not completed work. Investigate the
integrity diagnostic and recreate or revalidate affected work instead of
bypassing it. Live browser handles are process-scoped and must be reopened in a
resumed browser phase.

Use the parent session's authorized workspace and browser/tool configuration.
Keep generated files in the requested target directory; do not broaden
filesystem or network access to make a phase succeed. Browser screenshots link
to the configured Playwright or CloakBrowser artifact store. Repeated captures
are idempotent, and unavailable browser capability must remain visible as a
limitation.

## Common problems

- **Workflow not starting:** use `/workflow reconstruct_site` exactly; it is a
  built-in manual workflow, not an ordinary automatic trigger.
- **Bootstrap blocked:** inspect the research coverage report and baseline;
  complete missing observations or explicitly accept named unavailable cells
  through the gate's degraded-approval tool.
- **Transition did not happen:** inspect the current phase and call its
  transition tool with valid arguments. A summary in chat is not a transition.
- **Research is missing after a transition:** the tool stores the handoff
  summary, not the Markdown body. Write the required project file first.
- **Browser unavailable:** document the capability gap; do not substitute
  guessed observations or fake screenshots.
- **Resume uses an unexpected scope:** an existing run is bound to the profile
  and plan version in its manifest. Continue that run or intentionally start a
  new one with the desired scope.
- **Validation sends work backward:** inspect the rejection target and stale
  artifact set, fix the cause, and revalidate within the bounded re-entry
  budget.

## Phase-by-phase guides

This workflow has 41 canonical phase definitions; the profile-filtered graphs contain 19 phases for `static`, 20 for `application`, and 40 for `production` (the dynamic `page` phase can run once per discovered route). Read the focused guide for the active phase. The production-only phases each have their own implementation and verification references. See [`references/README.md`](references/README.md) for the phase map and links to every guide. These references document the phase-specific checklists, transition tools, evidence expectations, profile scope, and recovery behavior. Runtime tools and `evidence_plan.py` remain authoritative.

## Key points

- Select `reconstruct_site` for broad, production-oriented reconstruction.
- Research every relevant route and state before implementation.
- Write substantive Markdown handoffs before transition-tool calls.
- Pass the research gate with evidence, or explicit named degraded exceptions.
- Trust the active profile and phase graph, not stale phase-count assumptions.
- Validate with evidence; use bounded re-entry for defects and integrity-aware
  resume for interrupted runs.

## Source of truth and further reading

Runtime tools and phase prompts remain authoritative. For current contracts,
consult:

- `docs/guides/workflows.md` — workflow selection, configuration, research
  handoffs, evidence storage, validation, and resume behavior.
- `src/agenthicc/workflows/reconstruct_site/evidence_plan.py` — ordered phase
  graph, profiles, artifacts, and capabilities.
- `src/agenthicc/workflows/reconstruct_site/phase_impl.py` — phase prompts,
  transition tools, and handoff requirements.
- `src/agenthicc/workflows/reconstruct_site/runner.py` — execution, research
  gate, evidence persistence, resume, and re-entry.
- `src/agenthicc/workflows/reconstruct_site/research.py` and `evidence.py` —
  coverage, validation, and durable evidence contracts.
- `skills/authoring-workflows/SKILL.md` — general workflow-engine contracts.
