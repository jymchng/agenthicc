# Content and asset research reference

## Goal and source basis

Produce an evidence-backed inventory of the reference site's content and visual assets so implementation can reproduce the right material without inventing copy or wasting time recreating available resources. This phase is part of the pre-implementation research sequence described in `../SKILL.md` and implemented by `_make_content_assets_tools` in `../phase_impl.py`. It follows interaction analysis and precedes responsive research. The workflow explicitly requires substantive notes to be persisted before the transition call; the tool records a short summary only and does not create or validate this file.

## Concrete checklist

- Enumerate in-scope routes and identify each page's content regions: titles, body copy, labels, calls to action, navigation, metadata, lists, and repeated records.
- Record visible text verbatim where practical, plus hierarchy, approximate length, and whether content appears shared, route-specific, dynamic, or user-generated.
- Inventory imagery, logos, icons, fonts, video, illustrations, and downloadable files. For each item record where it appears, observed dimensions/aspect ratio, crop/focal point, format, likely role, and whether a source URL or local file was actually observed.
- Distinguish exact observed assets from inferred substitutes. Note copyright/licensing uncertainty and avoid downloading or reusing material unless permitted and available through authorized tools.
- Capture asset variants, responsive swaps, lazy-loading or fallback behavior when observable; record missing, blocked, or ambiguous items as explicit unknowns.
- Recommend reuse, recreation, or neutral placeholder per item, with rationale and implementation consequence. Do not silently replace meaningful imagery with generic stock.
- Cross-reference screenshots or browser artifacts by their stored identifiers/paths when available; do not claim a capture that was not made.

## Evidence and acceptance

Evidence should include route and browser-state references, source URLs where observed, measured dimensions where available, and confidence labels (observed, inferred, unknown). Acceptance requires coverage of every in-scope route and major content/asset region, a traceable disposition for every significant asset, and an explicit gap list. Explain how content length and image proportions affect layout. The handoff should be actionable for page implementation and should not overstate access to hidden APIs or files.

## Exact handoff and tool

Write the complete Markdown handoff to `<target-directory>/research/content_assets/asset-inventory.md` using the ordinary workspace `write_file` tool. Then call `submit_asset_inventory(summary)` with a concise index of the findings. This tool is implemented in `../phase_impl.py`; it rejects an empty summary and advances to responsive research, but does not inspect the Markdown file. Do not substitute conversation text for the file.

## Runtime limits and recovery

The runner bounds phase execution rather than allowing an endless wait: `../phase_impl.py` defines `_MAX_ATTEMPTS = 5`. Work within the configured workspace scope and available browser/tool capabilities. If an asset or route cannot be inspected, mark it unavailable and explain why; never fabricate evidence. If tool submission fails validation, complete or correct the written inventory and retry with a non-empty summary. Later research-gate findings can target `content_assets` for bounded re-entry; correct the specific missing evidence, rewrite the handoff, and resubmit. On resume, browser handles are process-scoped and must be reopened; verify persisted artifacts rather than assuming prior screenshots remain usable.
