# Tasks

Risk packs: Public API / CLI / script entry — selected (a script and a public static URL are removed; evidence: 4.1 grep, 2.2 tests, blast radius in the proposal). Legacy compatibility / examples — selected (runbook steps that used the file; evidence: section 3). Documentation / migration notes — selected (section 3 and task 5.1). File IO / path safety, Schema, Auth, Concurrency, Resource limits, Error handling / rollback, Config, Release / packaging — not selected: no runtime file IO, format, permission, shared state, error path, configuration or dependency changes.

## 1. Frontend (implementer)

- [x] 1.1 Confirm first: no field of the hook's result is read except `river`, `river` is always `null`, and no caller of `M11MapLibreSurface` (tests and e2e harnesses included) passes a non-null `nationalRiverGeo`. If any does, stop and report.
- [x] 1.2 Delete `apps/frontend/src/pages/m11/useNationalBasinGeo.ts` and `pages/m11/__tests__/useNationalBasinGeo.test.tsx`; remove the call and the prop from `OverviewPage.tsx`.
- [x] 1.3 `M11MapLibreSurface.tsx`: remove the `nationalRiverGeo` prop and the `legacy-geojson` branch; the source-type attribute is `vector` or empty.
- [x] 1.4 Delete `buildM11RenderedNationalRiverCollection` and its re-export, and the `meshRiverBasinIds` prop chain that existed only for it (its computation and comment in `OverviewPage.tsx`, the prop on the map wrapper and on `M11MapLibreSurface`), and the `OverviewBasin.latestForecastTime` field that only that computation read (the field, `basinRuns` and the `runs` input of `normalizeOverviewBasins`, the `runs:` argument at its two call sites; the run fetch stays). Anything else left without a user because of these deletions goes too, and is listed in the report.
- [x] 1.5 Mocked Playwright (`m11-routes.mocked.spec.ts`): register a request recorder before `goto('/')`, wait until the page has settled (the same wait the file already uses for a catalogue request, or network idle), then assert no recorded request has a pathname that starts with `/geo/`. Shown red against the unmodified page (the request is made).

## 2. Static asset, script, Python tests (implementer)

- [x] 2.1 Delete `apps/frontend/public/geo/national-basin-domain.geojson`, `scripts/geo/build_national_domain_geo.py`, and the script's per-file lint line in `pyproject.toml`.
- [x] 2.2 `tests/test_national_geo_scripts.py`: the domain entry of `GEO_SCRIPTS` and the domain-only test `test_national_domain_geo_discovers_nested_basins_root_layout` go; the comment that says the rule must behave identically in both builders is corrected. `tests/test_national_basin_geo.py`: the import of the domain script and the domain parameter of its three parametrized tests go; the river cases stay as they are.
- [x] 2.3 `tests/test_static_serving.py`: the two tests fetch the file that remains under `/geo`; same assertions.

## 3. Docs (orchestrator)

- [x] 3.1 `docs/runbooks/production-ops/file-provider-refresh.md`: remove the domain build command and the `jq` check; keep the river-network `source_generation` check; the dated sentence about the domain authority is marked as history.
- [x] 3.2 `docs/runbooks/display-readonly-live-mvt.md` and `apps/frontend/AGENTS.md` (hand-maintained scoped file): current descriptions corrected.
- [x] 3.3 `docs/runbooks/production-ops/operating-scope.md`: a note marking what was retired, the link to the deleted file replaced by plain text; history unchanged.

## 4. Evidence floor

- [x] 4.1 `git grep -n -e useNationalBasinGeo -e nationalRiverGeo -e buildM11RenderedNationalRiverCollection -e legacy-geojson -e meshRiverBasinIds -e latestForecastTime -- apps/frontend` and `git grep -n -e national-basin-domain -e build_national_domain_geo -- apps services packages workers scripts tests infra pyproject.toml .github instructions AGENTS.md CLAUDE.md`: zero matches (`docs/` keeps dated history and is classified by hand).
- [x] 4.2 `cd apps/frontend && pnpm typecheck && pnpm lint && pnpm test && pnpm build`; the mocked Playwright spec that holds the new assertion, and the specs that load `/`, green.
- [x] 4.3 After the build of 4.2 (the static-serving module skips without a built `dist`, and an older `dist` still holds the deleted file): `uv run pytest -q tests/test_static_serving.py` with its tests PASSED, not skipped. Also `uv run ruff check --no-cache .`; `uv run pytest -q tests/test_national_geo_scripts.py tests/test_national_basin_geo.py tests/test_national_river_geo.py tests/test_node27_retire_basin_apply.py`; entropy-audit tests; hard gate failing 0; markdown lint on the touched docs; `openspec validate --specs --strict --no-interactive` after archive and after 5.1.
- [ ] 4.4 CI: frontend lanes (build, every mocked E2E shard) and every shard of Unit Tests (full) green.
- [ ] 4.5 node-27: the Python test files of 4.3 in a throwaway worktree, receipt on the PR; `tests/test_static_serving.py` skips there (no frontend build in the worktree) and the receipt says so. The `/` browser receipt on the live site is produced when this build is served there, which needs its own go-ahead; not part of this PR.

## 5. After archive (orchestrator)

- [x] 5.1 In the same push as the archive and before the final `openspec validate --specs`: `openspec/specs/frontend-lint-and-layering/spec.md` — rename the scenario "Silent site now records the error" to "National basin geometry hook removed" (a MODIFIED delta cannot rename or drop a scenario). `openspec/specs/national-geo-basin-discovery/spec.md` — Purpose names the river builder only.
