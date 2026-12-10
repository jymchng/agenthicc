# Reconstruct-site phase references

These references describe **41 canonical phase definitions**, filtered by profile: `static` runs 19 phases, `application` runs 20, and `production` runs 40. The `page` phase is dynamic and may run repeatedly—once for each discovered route—so the actual number of phase executions can be higher. `data_layer` is application/production only, and the infrastructure/verification phases are production-only. A custom profile is a validated ordered subset, not a new graph. Legacy checkpoints can retain an earlier version of the plan.

Each phase reference distinguishes the phase prompt's task/evidence contract
from what its transition tool actually validates. In particular, a non-empty
summary does not by itself prove a test or observation occurred. Use the
workflow runtime and its recorded evidence as source of truth.

## Phase-by-phase guides

### Scope and research

1. [`init`](init.md) — agree on reference, target, constraints, route scope, and policies.
2. [`recon`](recon.md) — discover routes, surfaces, controls, and states.
3. [`visual_research`](visual_research.md) — measure visual details and capture reference evidence.
4. [`interaction_analysis`](interaction_analysis.md) — trace triggers, behavior, and state changes.
5. [`content_assets`](content_assets.md) — inventory content, media, fonts, icons, and reuse constraints.
6. [`responsive_research`](responsive_research.md) — observe reference behavior at configured viewports.
7. [`architecture`](architecture.md) — plan routes, data boundaries, and application structure.
8. [`design_system`](design_system.md) — derive reusable tokens and component patterns.
9. [`research_gate`](research_gate.md) — approve complete evidence or explicitly accepted unavailable cells.

### Implementation and quality

10. [`bootstrap`](bootstrap.md) — establish the app foundation.
11. [`global_shell`](global_shell.md) — build shared layout and global navigation.
12. [`component_system`](component_system.md) — implement reusable UI components.
13. [`page`](page.md) — implement each inventoried route; this phase repeats per route.
14. [`data_layer`](data_layer.md) — implement application data behavior (not in `static`).
15. [`responsive_pass`](responsive_pass.md) — verify/refine implemented responsive layouts.
16. [`visual_validation`](visual_validation.md) — compare implementation screenshots to the reference.
17. [`interaction_validation`](interaction_validation.md) — verify major user flows.
18. [`accessibility`](accessibility.md) — review semantic and assistive interaction quality.
19. [`performance`](performance.md) — inspect rendering, assets, caching, and bundle behavior.
20. [`fidelity_pass`](fidelity_pass.md) — perform final fine-grained visual polish.

### Production implementation and verification

The following pairs run only in `production`. Each verifier has its own guide
because its criteria and rejection loop are distinct from implementation.

21. [`sqlite_db`](sqlite_db.md) → [`verify_sqlite`](verify_sqlite.md)
22. [`prisma`](prisma.md) → [`verify_prisma`](verify_prisma.md)
23. [`tanstack_query`](tanstack_query.md) → [`verify_tanstack`](verify_tanstack.md)
24. [`env_config`](env_config.md) → [`verify_env`](verify_env.md)
25. [`docker`](docker.md) → [`verify_docker`](verify_docker.md)
26. [`netlify`](netlify.md) → [`verify_netlify`](verify_netlify.md)
27. [`caddy`](caddy.md) → [`verify_caddy`](verify_caddy.md)
28. [`package_commands`](package_commands.md) → [`verify_package`](verify_package.md)
29. [`scripts`](scripts.md) → [`verify_scripts`](verify_scripts.md)
30. [`docs`](docs.md) → [`verify_docs`](verify_docs.md)

### Completion

31. [`final_validation`](final_validation.md) — collect overall checks and complete or block the run.

The numbered list below is a navigation map, not execution order. The
canonical graph contains 41 phase definitions including ten production-only
implementation/verification pairs; those pairs contribute 20 separate phases.
See `evidence_plan.py` for precise ordering and profile filtering.

## Shared contracts and source pointers

For general workflow invocation and profile settings, read
[`docs/guides/workflows.md`](../../../../../docs/guides/workflows.md). The
phase graph and artifact declarations are in `evidence_plan.py`; prompts,
tools, and phase execution are in `phase_impl.py`; active dispatch, checkpoint
integrity, resume, and re-entry are in `runner.py`; coverage and evidence
contracts are in `research.py` and `evidence.py`. Keep workspace, network,
command, and browser access within the parent session's authorized policy.

These references are maintained documentation, not executable prompts or
substitutes for runtime validation. When phase behavior changes, update the
relevant phase guide and verify this index against the canonical plan.
