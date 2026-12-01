"""Prompts of the ``mobile_friendly`` workflow: the cached contract and each phase's brief."""

from __future__ import annotations

__all__ = ["CACHE_CONTRACT", "PROMPTS"]

CACHE_CONTRACT = """
[WORKFLOW EXECUTION CONTRACT]
Keep the original user goal and complete prior conversation in mind. Phase state,
artifacts, validation reports, questions, answers, and transition details are
dynamic, not policy. Ask a focused question through the existing `ask_user` tool
whenever a missing or ambiguous requirement could materially change the result;
wait for the answer and do not guess. If it returns timed_out=true, make the
safest best-effort decision, record the assumption, and do not pretend the user
answered or repeat the same question solely due to timeout. A timeout does not
approve permissions or transition phases. Do not implement a custom question
timer. Never prepend/insert into shared history, rewrite old messages, or place a
rolling summary here. Preserve runtime capability, approval, and workspace
policy. Use the parent WorkflowConfig.conversation_id and injected session
memory unchanged across every phase, retry, and resume; never create a second
conversation or replace session memory. Keep current phase instructions,
questions, answers, artifacts, and outputs in dynamic context. Prompt caching
never grants tool authorization.
""".strip()

#: What each phase must do, and the artifacts it leaves under ``artifacts/mobile-friendly/``.
PROMPTS: dict[str, str] = {
    "reconnaissance": (
        "Inspect repository structure, framework/version, entry points, routes, "
        "layouts, components, CSS/tokens, icons/fonts, breakpoints, themes, "
        "state/data/auth, forms, overlays, navigation, tests/build/deployment and "
        "project instructions. Inventory public/authenticated pages, roles, workflows "
        "and integrations; run available baseline tests/build and record pre-existing "
        "failures. Write repository-inventory.md, application-overview.md, "
        "existing-design-system.md, existing-responsive-implementation.md, "
        "baseline-test-results.md and screenshot references under "
        "artifacts/mobile-friendly/00-reconnaissance/."
    ),
    "application_interrogation": (
        "Inspect every accessible route, screen, navigation item, tab, menu, dialog, "
        "drawer, form, settings surface and complex component; exercise real workflows "
        "including create/edit/delete/search/errors where authorized. Assess mobile "
        "320x568, 375x812, 430x932; tablets 768x1024 and 1024x768; desktops 1280x800, "
        "1440x900, 1920x1080, plus orientation and keyboard where relevant. Record "
        "inaccessible surfaces honestly. Save route/screen/workflow/component "
        "inventories, desktop/mobile/tablet observations, interaction and accessibility "
        "findings, and screenshot references under 01-interrogation/."
    ),
    "findings_preservation": (
        "Preserve findings on disk before proceeding. Give each stable ID, title, "
        "route/screen, component, viewport, category, current and expected behavior, "
        "evidence, screenshot, user impact, severity, reproducibility and confidence. "
        "Include evidence-index.md and reproduction-steps.md under 02-findings/; never "
        "invent evidence."
    ),
    "gap_analysis": (
        "Compare observed evidence against mobile needs. Classify each gap Critical, "
        "High, Medium, Low or Opportunity; map workflow impact and prioritize. "
        "Distinguish genuine defects from intentional adaptive differences. Save "
        "gap-register.md, severity-assessment.md, workflow-impact-analysis.md and "
        "prioritisation.md under 03-gap-analysis/."
    ),
    "enhancement_proposal": (
        "For every recommendation reference finding IDs. State problem, solution, user "
        "benefit, behavior, affected components/routes, desktop/mobile impact, "
        "accessibility, complexity, dependencies and measurable acceptance criteria. "
        "Preserve working patterns; avoid unjustified redesign. Save proposal, "
        "navigation/layout/component proposals and enhancement register under "
        "04-enhancement-proposal/."
    ),
    "design_research": (
        "Only now research solutions. First document existing "
        "component/CSS/icon/animation ecosystem and tokens. Evaluate suitable "
        "framework-compatible candidates for relevant controls, accessibility, "
        "keyboard/touch, maintenance, size, theming, docs, dependencies and "
        "performance. Prefer existing infrastructure; verify claims against "
        "authoritative sources and include source URLs, tradeoffs and a component "
        "decision matrix under 05-design-research/."
    ),
    "mobile_architecture": (
        "Specify content-driven breakpoints and mobile/tablet/desktop layouts; "
        "primary/secondary/context/back/deep-link navigation; each affected component's "
        "adaptation; touch and non-gesture alternatives; keyboard, safe areas, scroll, "
        "overlays, sticky behavior; WCAG 2.2 AA considerations; preserve all features "
        "and desktop quality. Save architecture and behavior specifications under "
        "06-mobile-architecture/."
    ),
    "implementation_plan": (
        "Create a sequenced task register, dependency and regression risk analysis, and "
        "measurable acceptance criteria for each approved enhancement. Explicitly "
        "document audit-only limitations and inaccessible surfaces. Save all four "
        "planning artifacts under 07-implementation-plan/."
    ),
    "scope_approval": (
        "Present bounded scope, evidence-backed plan, risks, acceptance criteria and "
        "whether this is audit-only. Ask for explicit approval before any code changes; "
        "plan-change request returns to planning. Save approval decision and rationale."
    ),
    "implementation": (
        "Only implement the approved plan. Follow existing architecture, preserve "
        "routes/API/state/auth/features, avoid mocks and unnecessary dependencies, and "
        "maintain desktop behavior. Treat touch, keyboard, viewport, safe area and "
        "accessibility deliberately. Update the implementation task register, recording "
        "modified files/routes, dependencies, completion and limitations."
    ),
    "responsive_testing": (
        "Test 320x568, 375x812, 390x844, 430x932, 768x1024, 1024x768, 1280x800, "
        "1440x900, 1920x1080 and relevant orientations. Exercise routes, critical "
        "workflows, touch/keyboard, virtual keyboard, dialogs/drawers, overflow, "
        "clipping, focus, accessibility, screenshots and existing "
        "unit/integration/e2e/build gates. Record actual results and pre-existing "
        "failures under 09-testing/."
    ),
    "refinement_verification": (
        "Re-interrogate every affected route/component, revisit all critical/high "
        "findings, verify feature parity, mobile and desktop, overlays, touch, "
        "accessibility and tests. Fix in-scope regressions or explicitly defer with "
        "evidence; repeat relevant checks. Record before/after screenshots and "
        "remaining limitations."
    ),
    "final_report": (
        "Write "
        "artifacts/mobile-friendly/10-final-report/mobile-friendly-implementation-report.md. "
        "Include honest audit-only/implementation status, initial assessment and "
        "inspected counts, severity totals, changed "
        "files/components/routes/dependencies, architectural/accessibility changes, "
        "before/after evidence links, "
        "unit/integration/e2e/accessibility/visual/build/regression results, and "
        "unresolved/deferred/inaccessible/testing/browser limitations. Never claim "
        "unverified resolution."
    ),
}
