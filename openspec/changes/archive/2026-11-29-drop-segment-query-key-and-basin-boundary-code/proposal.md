# Drop the `segmentId` query key and the unreachable basin-boundary and old layer-panel code

Issue #3503 (Epic #3217). Owner rulings 2026-11-30 on #3495: A1 remove the `segmentId` parameter; A4 the map does not show basin boundaries, so delete the click branch and the switch nothing can reach.

## Why

Two pieces of single-map state produce no visible effect.

- `/segments/:segmentId` redirects to `/?segmentId=…`, the query state parses and rewrites the key, and the overview page puts it only into the request scope identity. It is sent to no API and opens nothing: the river curve window opens only from a map click. Changing the key forces a full overview reload for nothing.
- `m11BasinBoundaryOverlayEnabled` is the constant `false`. The basin feature collection is always empty, the basin fill layer and basin name markers never mount, the `'basin'` click target and the camera fit it drove are unreachable, and so is the "basin layer unavailable" status overlay. `LayerGroupControls`, `LayerLegendPanel` and `basePlaceholders` in `M11Controls.tsx` are rendered by nothing.

The specs were already changed in #3501 to say that no boundary is drawn. Sentences in nine capabilities still condition on a basin fill layer, on the `segmentId` key, or name `LayerGroupControls`.

## What changes

- A1: `/segments/:segmentId` redirects to `/` and drops the path parameter, keeping the rest of the query. The `segmentId` key leaves the query state (type, default, parser, serializer) and the request scope. `/?segmentId=x` is normalised away like any unknown key.
- A4: delete the switch, the basin feature collection builders and types, the basin fill / outline layers and label markers, the `'basin'` hover and click branches, the basin camera fit (`setBasinFit`, the `fitTo` prop and its camera branch when nothing else feeds it), the "basin layer unavailable" overlay and the props that only fed it (`boundaryLoading`, basin counts), the static basin bbox fallback when the camera fit was its only reader, and the unrendered `LayerGroupControls` / `LayerLegendPanel` / `basePlaceholders` with the helpers only they used. Frontend overview types and normalizers lose `bbox`, `boundary` and `areaKm2` when no reader remains; the backend response is not changed.
- Specs: those sentences are corrected (see the deltas), and `frontend-navigation-state`, which owns the query-key contract, states that `segmentId` is not a query key and is dropped. One scenario of `single-map-shell-routing` is retitled by hand after archive.
- `docs/governance/DOC_STATUS.md`: the legacy alias lines stop claiming that `/basins/:basinId` and `/segments/:segmentId` carry their parameter into the query, and stop listing `/flood-alerts`, which is not a route. `README.md` carries the same table and gets the same correction.
- `docs/runbooks/tier-node27-timeseries-storage.md`: the click-target order in the live river-click procedure loses "basin fill".

## Must preserve

- River click (including the shared-reach rule), station and cluster click, hover highlight, precipitation overlay, timeline and control bar behaviour: unchanged. Click priority among the remaining targets is unchanged.
- Old links do not error: `/segments/<id>?source=ifs` lands on `/?source=ifs`; `/?segmentId=<id>` loads the overview and the key is stripped.
- `/basins/:basinId` and `/meteorology` redirects: unchanged.
- `segmentId` as the river popup's / API's / live-evidence lanes' identifier is untouched; only the URL query key goes.
- `m11LayerCatalogPendingDisabledReason` (used by the bottom control bar) stays.
- The three remaining map status overlays keep their order and placement.

## Out of scope

Backend API; the `useNationalBasinGeo` hook, which after this change fetches `/geo/national-basin-domain.geojson` for nothing (its two readers were the deleted camera fit and status overlay; removing it touches `frontend-lint-and-layering`, the static-geo build and ops checks, so it is a separate issue); `m11BasemapOptions` and `m11FallbackLegends` exports that already had no reader (reported, not removed here unless they fall inside a deleted block); overview basin fields `riverCount`, `activeModelCount`, `basinGroup`, `qualityNote` that have no production reader (reported).

## Fixture level and risk packs

`standard`, deletion-only. Risk packs: `url-compat` (old links must not error), `shared-code-deletion`.

## Takes effect

When the frontend build is served on node-27, which is a separate production action. The live browser receipt for `/` is produced then.
