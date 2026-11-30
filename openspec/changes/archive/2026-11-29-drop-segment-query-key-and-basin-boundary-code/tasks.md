# Tasks

## 1. Code and tests (implementer)

- [x] 1.1 A1: bare redirect for `/segments/:segmentId`; remove the `segmentId` key from the query state, the request scope and their fixtures; add redirect and strip tests.
- [x] 1.2 A4: delete the basin-boundary switch and everything only it gated (builders, types, layers, label markers, hover and click branches, camera fit, status overlay and the props that only fed it).
- [x] 1.3 A4: delete the unrendered `LayerGroupControls`, `LayerLegendPanel`, `basePlaceholders` and helpers only they used; keep `m11LayerCatalogPendingDisabledReason`.
- [x] 1.4 Remove frontend overview fields and helpers left without a reader (`bbox`, `boundary`, `areaKm2`, the static bbox fallback) where the closure proves it.
- [x] 1.5 Update tests and mocked Playwright support that referenced the deleted ids or props; delete tests that covered only dead code.

## 2. Spec and doc edits a delta cannot carry (orchestrator, after archive)

- [x] 2.1 `single-map-shell-routing`: retitle the scenario "缺 basin 上下文的 segment 深链 honest 处理" to "旧 segments 路由丢弃路径参数".
- [x] 2.2 `docs/governance/DOC_STATUS.md`: correct the legacy alias lines and the active-route description.
- [x] 2.3 `docs/runbooks/tier-node27-timeseries-storage.md`: drop "basin fill" from the click-target order.
- [x] 2.4 `README.md`: correct the legacy route table (same three rows as `DOC_STATUS.md`).

## 3. Evidence floor

- [x] 3.1 `git grep -n -w segmentId -- apps/frontend/src` leaves only non-URL uses, each explained; `git grep -n -e m11BasinBoundaryOverlayEnabled -e LayerGroupControls -e LayerLegendPanel -e basePlaceholders -e setBasinFit -e M11_BASIN_ -e m11-basin- -e basin-boundaries -e buildBasinFeatureCollection -e countSkippedBasinGeometries -e boundaryLoading -- apps/frontend/src 'apps/frontend/e2e/*.ts' 'apps/frontend/e2e/support'` has no hit (the historical screenshot names in `e2e/m11-visual-evidence.md` are not code). The closure conclusion for each conditional deletion (`fitTo`, `boundaryLoading`, the static bbox fallback, `bbox` / `boundary` / `areaKm2`, the `data-*` attributes) is recorded in the PR body.
- [x] 3.2 Pinned by tests: in `AppLegacyRoutes.test.tsx` (redirect target before normalisation) `/segments/seg-1?source=ifs` → `/?source=ifs`, `/meteorology?source=ifs` keeps `source=ifs` and adds `metStations=1`, `/meteorology?metStations=0` keeps `metStations=0`; at page level `/?segmentId=x` is replaced by a URL without the key and the overview renders; in `m11QueryState.test.ts` the key is neither parsed nor serialised; one mocked Playwright test for the `/segments` redirect and the strip.
- [x] 3.3 `pnpm typecheck`, `pnpm lint`, `pnpm test`, `pnpm build` green; the mocked Playwright specs for routes, river open, shared reach, station open, overlay collision and mobile notices green locally.
- [x] 3.4 `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.5 CI: Frontend Build and every shard of Frontend E2E (mocked) green.
- [ ] 3.6 node-27 `/` browser receipt: produced when the build is served (separate authorisation); not part of this PR.
