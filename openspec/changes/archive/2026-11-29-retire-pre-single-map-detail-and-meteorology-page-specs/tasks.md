# Tasks

## 1. Spec deltas

- [x] 1.1 (#3489 item 29) `segment-detail-route-state`: "Full-screen segment detail route" removed; the
  capability is retired.
- [x] 1.2 (item 30) `segment-detail-data-contract`: "Normalized segment detail view model" removed; the
  capability is retired.
- [x] 1.3 (item 31) `segment-detail-forecast-chart`: "Multi-source forecast chart" removed; the capability is
  retired.
- [x] 1.4 (item 32) `segment-detail-station-forcing`: "Station forcing side panel" removed; the capability is
  retired.
- [x] 1.5 (item 33) `meteorology-navigation-contract`: "Meteorology navigation and tabs" removed; the
  capability is retired.
- [x] 1.6 (item 34) `meteorology-grid-page`: "Meteorology grid page" removed; the capability is retired.
- [x] 1.7 (item 35) `meteorology-station-page`: "Meteorology station page" removed; the capability is
  retired.
- [x] 1.8 (item 36) `hydromet-multibasin-display`: "流域选择器数据驱动" removed and "全国总览流域清单数据驱动"
  added; "strict identity 贯穿多流域（前端一致性）" modified (each basin's own `basin_id`).
- [x] 1.9 (item 37) `map-layer-timeline-controls`: "Source and scenario controls drive layer data" removed
  and "Source selection drives layer data" added (two scenario titles corrected, "comparison availability"
  dropped).
- [x] 1.10 (item 43) `visual-token-alignment`: "Visual token alignment" modified (scenario "Status colors"
  names the single-map page and the monitoring page).

## 2. Archive-time edits (orchestrator)

- [x] 2.1 Before the archive, in the seven retired main specs rewrite every scenario line `WHEN …` /
  `THEN …` / `AND …` as a bullet (`- **WHEN** …`), so that the archive can account for every line and retire
  the capability. The archive itself refuses the retirement while a line is unaccounted for.
- [x] 2.2 After the archive, confirm the seven directories under `openspec/specs/` are gone, and rewrite the
  Purpose of `hydromet-multibasin-display` (no basin selector).
- [x] 2.3 (items 42, 44) Write the `Archive status:` block into the Purpose of
  `responsive-screenshot-evidence` and of `visual-regression-governance` by hand.
  `responsive-screenshot-evidence` keeps both of its requirements under the block.

- [x] 2.4 After review, by hand in the main specs: `single-map-shell-routing` scenario "缺 basin 上下文的 segment 深链
  honest 处理" no longer promises a prompt to pick a basin (there is no selector; the page renders the national
  overview and opens no river window); `hydromet-multibasin-display` scenario "新流域自动纳入全国总览" drops the
  basin-boundary click (no boundary is drawn); `map-feature-popups` gains scenario "代站曲线的质量标记如实显示" (the QC,
  truncated and capped badges of the station popup, whose only statement was in the retired
  `meteorology-station-page`); the Purpose of `responsive-screenshot-evidence` puts the #2436 rule in the past.

## Evidence Floor

- [x] `openspec validate retire-pre-single-map-detail-and-meteorology-page-specs --strict --no-interactive`
  reports the change valid.
- [x] After the archive, `openspec validate --specs --strict --no-interactive` passes, and
  `git grep -n -E "segment-detail-(route-state|data-contract|forecast-chart|station-forcing)|meteorology-(navigation-contract|grid-page|station-page)" -- openspec/specs openspec/project-profile.md openspec/glossary.md docs scripts tests apps/frontend`
  prints nothing.
- [x] `uv run pytest -q` on the test files that read a touched spec: none does (no file under `tests/` or
  `scripts/` names any of the ten capabilities). The entropy audit walks `openspec/specs`, so run
  `uv run pytest -q tests/test_entropy_audit_route_authority_lists.py tests/test_entropy_audit_topology_authority.py`
  after the seven directories are deleted.
