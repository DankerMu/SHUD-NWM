# Narrow the frontend source domain to `gfs | ifs`

Issue #3504 (Epic #3217). Owner ruling 2026-11-30 on #3495: the `compare` and `best` source options are retired together with their URL values; an old link with `source=best` or `source=compare` falls back to the default source GFS without an error.

## Why

The single-map page offers two sources, GFS and IFS. The query state still accepts four: `best` and `compare` were the basin-detail choices "Best Available" and "GFS + IFS 对比", retired with that lane (#2109 decision B). Nothing renders them: the only component that shows source options filters the list down to GFS and IFS. But the values still parse, so every layer below carries a branch for them: `best` is mapped to `gfs` for the cycle list, the valid times and the precipitation overlay while its runs request carries no source at all, `compare` resolves to no concrete source, which blanks the cycle list, the valid times and the precipitation overlay and leaves no source button pressed. `provenanceLabel` and `comparisonAvailable` are produced and read by nothing. A group of cross-page handoff helpers in `OverviewPage.tsx` has no production caller at all.

## What changes

- `M11Source` becomes `'gfs' | 'ifs'`. The parser already maps an unknown value to the default; `best` and `compare` become unknown values. The page's existing normalisation then replaces the URL (the default source is omitted from the canonical query).
- Deleted because only those two values needed them: the two entries in `sourceOptions` and the filter that hid them; `resolveNationalScaleSource` and `nationalConcreteSource` (both become the identity); the `best` / `compare` arms in the source-scenario selection, the overview summary, the request plan and the store; `comparisonAvailable`, `provenanceLabel` and the label builder; the `no_concrete_source` arm of the precipitation overlay and its notice, when a concrete source can no longer be absent; the `'GFS+IFS'` resolved source and the branch that mapped it to a station-series availability (the popup's prop type loses the member), when `compare` was its only origin; the unreferenced cross-page handoff helpers (`contextHandoff` and what only it used).
- Specs: five capabilities stop describing `best` / `compare` as restorable source values and state the fallback instead; `frontend-river-click-live-evidence` gets its stated shipping default corrected to `source=gfs`; `frontend-navigation-state` loses "Cross-page handoff preserves relevant context", which nothing implements. `legacy-display-page-retirement` loses "AppRoutes 与受影响测试更新为单页地图模型", a migration instruction for a test file that is deleted here. Four scenarios that only described the retired values are removed by hand after archive, and the `frontend-navigation-state` Purpose loses the sentence that summarised the removed handoff requirement.

## Must preserve

- GFS / IFS selection, the cycle list and valid times per source, precipitation overlay, stations, timeline: unchanged for `source=gfs`, `source=ifs` and no `source`.
- An unknown `source` value already falls back to GFS and is normalised away; that path is unchanged and now also serves `best` and `compare`.
- The river curve window loads both GFS and IFS for its segment whatever the selector says. That is not the `compare` option and stays.
- The station curve window still requests no series until the overview has resolved a concrete GFS/IFS source for the selection.
- Backend API and generated API types: untouched. The backend's own "best available" concept is a different thing and stays.

## Out of scope

`m11BasemapOptions` / `m11FallbackLegends`; `useNationalBasinGeo` (#3510); `fetchBasins` pagination and copy (#3505).

## Fixture level and risk packs

`standard`. Risk packs: `url-compat` (old links must not error or blank the page), `state-domain-narrowing` (a branch deleted as unreachable must be unreachable for every remaining value).

## Takes effect

When the frontend build is served on node-27 (separate authorisation); the live browser receipt for `/` is produced then.
