# Delete `useNationalBasinGeo` and retire the static national domain file

Issue #3510 (Epic #3217). Owner decision 2026-12-04: the static file, its build script and the runbook check that uses the file retire with the hook.

```text
Issue type: refactor
Fixture level: compact
Upstream suggested level: standard (override: the contract defines none|compact|expanded; nothing with a reader changes, no runtime publish/delete behaviour)
Blast radius: the public URL /geo/national-basin-domain.geojson answers 404 once this build is served (the /geo static mount is registered before the SPA fallback); no consumer in the repository; a tab still running the old bundle gets a 404 into the hook's `error`, which nothing reads, so nothing changes on screen
Selected risk packs: Public API / CLI / script entry; Legacy compatibility / examples; Documentation / migration notes
Evidence floor: frontend typecheck, lint, unit tests, build and the mocked Playwright spec with the new assertion; the Python tests of the remaining geo builder and of the static mount; ruff; openspec validate
```

## Why

Every visit to the single-map page fetches `/geo/national-basin-domain.geojson` (0.34 MB) and nothing reads the result. `useNationalBasinGeo` had two readers of its `domain` and `loading` fields; both sat behind a switch that was always off and were deleted in #3503. Its `river` field is always `null` and is passed to the map as `nationalRiverGeo`, where the only code that reads it chooses a `legacy-geojson` source type that therefore never occurs. `error` has no reader.

With the hook gone the static file has no reader at all: the API mounts the built `geo/` directory as static files and does not read the file itself.

## What changes

Frontend:

- Delete `useNationalBasinGeo.ts` and its test; `OverviewPage.tsx` no longer calls it.
- Remove the `nationalRiverGeo` prop from `OverviewPage`'s map wrapper and from `M11MapLibreSurface`, with the `legacy-geojson` branch it fed; `data-national-river-source-type` is `vector` when the vector source is present and empty otherwise, as it already is in production.
- Delete `buildM11RenderedNationalRiverCollection` (`m11MapBuilders.ts`): no caller. With it goes the `meshRiverBasinIds` prop chain, whose only designed consumer it was (the map surface declares the prop and never reads it). That computation was in turn the only reader of `OverviewBasin.latestForecastTime`, so the field, its computation in `normalizeOverviewBasins` and the normalizer's `runs` input go as well; the run list is still fetched for its other readers.
- One mocked Playwright assertion: loading `/` makes no request under `/geo/`.

Static asset and script:

- Delete `apps/frontend/public/geo/national-basin-domain.geojson`, `scripts/geo/build_national_domain_geo.py` and its lint exemption line in `pyproject.toml`.
- Python tests that loaded the script: the domain entries go from `tests/test_national_geo_scripts.py` and `tests/test_national_basin_geo.py`; `tests/test_static_serving.py` keeps pinning the `/geo` static mount (JSON not the SPA fallback, cache header, ETag revalidation) against the file that remains there.

Docs and specs:

- `docs/runbooks/production-ops/file-provider-refresh.md`: the domain build command and the `jq` check on the file go; the river-network `source_generation` check stays.
- `docs/runbooks/display-readonly-live-mvt.md`, `apps/frontend/AGENTS.md`: current descriptions that name the hook or the static basin display are corrected. `docs/runbooks/production-ops/operating-scope.md`: dated history is kept, with a note saying what was retired.
- Specs: `frontend-lint-and-layering` (the normalizer requirement no longer names the hook; its scenario about the hook's error is repurposed to "the hook is gone" and renamed by hand after archive, because a MODIFIED delta cannot drop or rename a scenario), `national-geo-basin-discovery` (requirement renamed: one builder left), `national-overview-page` (the page requests no static national geometry file).

## Must preserve

- The national river layer from vector tiles, river click, stations, precipitation overlay: unchanged. `data-national-river-source-type="vector"`, `data-national-river-generation`, `data-national-river-feature-count` stay.
- `apps/frontend/public/geo/national-basin-river.geojson`, `scripts/geo/build_national_river_geo.py`, `tests/test_national_river_geo.py`, the `/geo` static mount: untouched (see Out of scope).
- `scripts/basin_retirement/model.py`: its note that the frontend's static geojson is not filtered stays true for the river file; untouched.

## Out of scope

- `national-basin-river.geojson` (8.85 MB) has no reader either: the hook never fetched it and nothing else does. It, its build script, its tests, the `/geo` mount and the basin-retirement note form one more retirement. The owner's decision covered the domain file only. Reported; follow-up: #3526.
- MapLibre's tile transport (`m11MvtRetryProtocol.ts`) is a raw `fetch` that does not go through the error normalizer. Pre-existing; reported.

`design.md` is omitted: deletion of code with no reader; no shared entrypoint, format or state changes.
