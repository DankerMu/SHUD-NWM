# Retire the segment-detail and meteorology-page specs; correct three frontend specs (#3489)

Fixture level: light. Risk packs: none (spec text only). Review seats: one (spec against code).

## Why

The display frontend is one full-screen map page at `/`. `/segments/:segmentId` and `/meteorology` are
redirects to it. Seven capability specs still describe a segment detail page and a meteorology page with
grid and station tabs; neither page exists. Three more specs carry single statements the code contradicts:
a basin selector, two scenario titles that say the opposite of their bodies, and a basin page in a list of
pages. #3489 lists them as items 29-37 and 43 of its frontend section.

## Verdict per capability

Evidence read on `cc98ff053`. Paths are under `apps/frontend/src/`. "Owner" is the current spec that
states the surviving behaviour.

### Retired as capabilities (every requirement removed)

| # | Capability | Evidence | Owner of what survives |
|---|---|---|---|
| 29 | `segment-detail-route-state` | `App.tsx` routes `/segments/:segmentId` to `LegacyRedirect`; `pages/` holds no detail page | `single-map-shell-routing` (redirect), `map-feature-popups` (river curve window) |
| 30 | `segment-detail-data-contract` | no view model; `components/map/M11RiverForecastPanel.tsx` `segmentIdentity` builds identity from the clicked feature | `map-feature-popups`, `hydromet-multibasin-display` (strict identity) |
| 31 | `segment-detail-forecast-chart` | `lib/hydroMet/riverForecast.ts` sends `include_analysis: false`; `components/charts/ForecastChart.tsx` has no threshold, peak mark or toggle | `multi-source-comparison-ui` (curves, IFS 06/18 horizon) |
| 32 | `segment-detail-station-forcing` | no side panel; stations open `components/map/M11StationForcingPopup.tsx` from the map layer | `met-station-cluster-layer`, `map-feature-popups`, `hydromet-multibasin-display` |
| 33 | `meteorology-navigation-contract` | `App.tsx` routes `/meteorology` to `LegacyRedirect` with `metStations=1`; `lib/m11/queryState.ts` parses no `tab` | `single-map-shell-routing` |
| 34 | `meteorology-grid-page` | no grid page; the only gridded layer is `components/map/m11PrecipOverlay.ts` | `precipitation-raster-overlay`, `map-layer-timeline-controls` (layer controls) |
| 35 | `meteorology-station-page` | no station page, list or `stationId` query key; stations are a map layer plus a curve window | `met-station-cluster-layer`, `map-feature-popups`, `hydromet-multibasin-display` |

Each REMOVED entry names, per scenario group, the owning requirement or says the behaviour is gone.

### Corrected

| # | Capability | Evidence | Edit |
|---|---|---|---|
| 36 | `hydromet-multibasin-display` | `stores/overviewDataStore.ts` `fetchBasins` loads the whole list; `pages/OverviewPage.tsx` puts every basin in `visibleBasinIdList`; no selector component exists | "流域选择器数据驱动" replaced by "全国总览流域清单数据驱动"; in "strict identity 贯穿多流域（前端一致性）" latest-product carries each basin's own `basin_id` |
| 37 | `map-layer-timeline-controls` | `pages/m11/M11BottomControlBar.tsx` offers GFS and IFS only; `SourceScenarioControls` (the one place that shows a comparison availability) is rendered nowhere | "Source and scenario controls drive layer data" replaced by "Source selection drives layer data": two scenario titles corrected, "comparison availability" dropped |
| 43 | `visual-token-alignment` | `pages/` holds `OverviewPage`, `MonitoringPage`, `ModelAssetsPage`; `/basins/:basinId` is a redirect | scenario "Status colors": "overview, basin, and monitoring pages" becomes "the single-map page and monitoring page" |

### Marked historical, not moved (items 42 and 44, owner ruling)

`responsive-screenshot-evidence` and `visual-regression-governance` become historical baselines as a whole,
by a Purpose-level `Archive status:` block. In `responsive-screenshot-evidence` the block also covers the
second requirement, "Live browser evidence MUST declare its origin's authorization state for external map
providers" (#2436). That is intended: its premise — a browser-side provider key authorised per origin, so that
a loopback origin gets a different provider answer — ended with the same-origin basemap proxy
(`apps/api/routes/basemap.py`, #2550); `docs/runbooks/node-27-bringup-checklist.md` states that the origin
difference no longer exists. The requirement is kept as a record and is not moved into a current capability.

## Decisions

- **D1 A requirement whose scenario title changes is REMOVED plus ADDED under a new requirement title.**
  `openspec validate` and `openspec archive` both refuse a MODIFIED block that lacks a scenario name the
  current spec has, and refuse one requirement name in both REMOVED and ADDED. Items 36 (first requirement)
  and 37 therefore get new requirement titles; the ADDED blocks are cut from the main spec and edited by
  exact-once replacement (a working script, not tracked). The added requirement lands at the end of its
  spec.
- **D2 Retirement follows #3243.** `.openspec.yaml` declares `retire_capabilities: true`; the archive deletes
  a main spec whose last requirement is removed.
- **D3 The seven retired specs need one edit before the archive.** Their scenarios are plain `WHEN …` /
  `THEN …` lines, not bullets. The archive counts such lines as content it cannot name and refuses the
  retirement. Rewriting each line as
  `- **WHEN** …` / `- **THEN** …` in the seven main specs clears it; this is the same kind of archive-time
  edit as task 4.1 of #3243.
- **D4 Normative text names files, not lines.**

## Not in this change

- Any code, test or doc. Where spec and code disagree, the spec follows.
- Purposes (a delta cannot carry one): `hydromet-multibasin-display` still says "a basin selector"; the
  orchestrator rewrites it after the archive.
- `responsive-screenshot-evidence` and `visual-regression-governance` (items 42, 44): marked historical by a
  Purpose-level `Archive status:` block written by hand, not by a delta. Their M15 requirements are not
  modified.
- `frontend-production-readiness` and `precipitation-raster-overlay` (items 40, 41): ruled not contradictions.
- `/?segmentId=<id>` opens no river window: `pages/OverviewPage.tsx` only feeds the key into the data request
  scope. `single-map-shell-routing` scenario "缺 basin 上下文的 segment 深链 honest 处理" promises an empty
  state that asks for a basin; no such state is rendered. Reported, not changed.
- `meteorology-grid-layer-contract` and `meteorology-station-contract` describe the data contracts of the
  same two retired pages; `ops-display-downgrade` "/meteorology 合同门控保持不变" names a
  `hasMinimumMeteorologyContracts()` gate that no longer exists; `state-and-accessibility-conformance`
  scenario "Extended state matrix" lists segment detail and meteorology routes. Reported, not changed.
- In the source-change scenario of item 37, "summaries" and "selected segment forecast data" are left as
  they are (the river curve window loads both sources whatever the selector says); the same words stand in
  scenario "Timeline slider is dragged" of another requirement. Reported, not changed.
