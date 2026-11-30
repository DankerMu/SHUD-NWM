# Tasks

## 1. Code and tests (implementer)

- [x] 1.1 Narrow `M11Source` and the parser's accepted list to `gfs | ifs`; remove the two option entries and the control-bar filter.
- [x] 1.2 Remove the branches, helpers and fields that existed only for `best` / `compare` (see proposal), proving for each that it is unreachable for `gfs` and `ifs`.
- [x] 1.3 Remove the unreferenced cross-page handoff helpers and the test that only exercised them.
- [x] 1.4 Tests, by level. Unit (`m11QueryState.test.ts`): `best`, `compare`, an unknown value and upper-case `IFS` parse to `gfs` / `ifs`; serialisation omits the default source; `needsM11QueryReplacement` is true for the three fallback inputs. Page level: for `/?source=best` and `/?source=compare` the first navigation is one `REPLACE`, the GFS button is the pressed one, the cycles, valid-times and precipitation requests use GFS, no request names `best` or `compare`, and `m11-overview-empty` is absent. Mocked Playwright: the final URL has no `source`, GFS is pressed, the map is visible, no empty or error state.
- [x] 1.5 Update or delete tests that used `best` / `compare` as a source; keep every assertion about GFS / IFS behaviour.

## 2. Spec edits a delta cannot carry (orchestrator, after archive)

- [x] 2.1 `map-layer-timeline-controls`: delete the scenarios "Best Available is retired" and "GFS and IFS comparison is retired".
- [x] 2.2 `overview-data-contracts`: delete the scenario "Compare detail surfaces need aggregation".
- [x] 2.3 `precipitation-raster-overlay`: delete the scenario "Non-concrete source resolves or hides" (its WHEN can no longer occur; the "no request names `best` or `compare`" clause is carried by the requirement body).
- [x] 2.4 `frontend-navigation-state` Purpose: drop the sentence "Require operator context to carry over from the overview to monitoring", which summarised the removed requirement; the Purpose then ends "… and the retired `basinId` key dropped, and tests that cover routes, query parsing and serialization."

## 3. Evidence floor

- [x] 3.1 `git grep -n -i -w -E -e 'best|compare|Best Available|nationalConcreteSource|resolveNationalScaleSource|no_concrete_source|provenanceLabel|comparisonAvailable|contextHandoff' -e "GFS \+ IFS 对比" -- apps/frontend/src apps/frontend/e2e ':!apps/frontend/src/api/types.ts' ':!apps/frontend/e2e/*.md'` leaves only the URL-fallback tests, the `compare` comparator functions and unrelated prose (each explained); `git grep -n -F -e "'GFS+IFS'" -e 'initialSource="GFS+IFS"' -- apps/frontend/src` has no hit.
- [x] 3.2 `/?source=best` and `/?source=compare` load with GFS selected, GFS data requests, and a normalised URL: pinned by unit, page-level and one mocked Playwright test.
- [x] 3.3 `pnpm typecheck`, `pnpm lint`, `pnpm test`, `pnpm build` green; `pnpm check:api-types` unchanged; mocked Playwright specs for routes, the control bars and the sheet-yields-chrome spec green locally.
- [x] 3.4 `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.5 CI: Frontend Build and every shard of Frontend E2E (mocked) green.
- [ ] 3.6 node-27 `/` browser receipt: produced when the build is served (separate authorisation); not part of this PR.
