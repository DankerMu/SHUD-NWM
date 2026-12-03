# Tasks

## 1. Code and tests (implementer)

- [x] 1.1 `fetchBasins` pages until a short page; page cap constant `BASIN_LIST_MAX_PAGES` (10); rejects with an ordinary error when the cap is reached on a full page; a failed or malformed page fails the list; rows de-duplicated by `basin_id`, first occurrence kept.
- [x] 1.2 Store tests: two pages (200 + n) all reach the overview, requests are `offset=0` then `offset=200`; exactly one full page then an empty page; fewer than a page → one request; empty list → one request; cap reached → `bootstrapError` and the enrichment `error` are both `basins: 暂不可用`, the overview has no basins, exactly `BASIN_LIST_MAX_PAGES` requests were made; second page API error → same error, no basin from page one; malformed second page → `basins: 数据异常`, no basin from page one; a `basin_id` repeated across two pages appears once. Page level: with the cap reached and the station overlay off, `m11-overview-empty` shows the error.
- [x] 1.3 Multi-page tests use a per-test override that answers by `offset`; the shared mocks (which return at most a few rows and ignore `offset`) stay as they are.
- [x] 1.4 Copy: river window "未能确定该河段所属流域，暂无预报数据"; station window "未能确定该站点所属流域，暂无数据"; tests updated, still asserting no request is issued; the station test renders with `initialSource="GFS"` and `basinId={null}` so the missing basin is the only reason; no test uses the old literal, not even in a negative assertion.

## 2. Evidence floor

- [x] 2.1 `git grep -n '请选择流域' -- apps/frontend openspec/specs docs` has no hit.
- [x] 2.2 `pnpm typecheck`, `pnpm lint`, `pnpm test`, `pnpm build` green; mocked Playwright specs that open the river and station windows green locally.
- [x] 2.3 Mutation checks: stop after the first page → the two-page test fails; drop the cap check → the cap test fails deterministically (its mock returns `BASIN_LIST_MAX_PAGES + 1` full pages and then a short one, so without the cap the fetch succeeds); return the fetched pages on a mid-way failure → the second-page-error test fails; swap the page order → the order assertion fails.
- [x] 2.4 `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 2.5 CI: Frontend Build and every shard of Frontend E2E (mocked) green.
- [ ] 2.6 node-27 `/` browser receipt: produced when the build is served (separate authorisation); not part of this PR.
