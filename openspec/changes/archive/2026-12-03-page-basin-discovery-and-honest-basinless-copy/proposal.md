# Page the basin discovery list; say honestly why a basin-less curve window has no data

Issue #3505 (Epic #3217). Owner rulings on #3495 (2026-11-30): A6 `fetchBasins` pages until the list is complete; A5 the copy "请选择流域" is replaced. Owner re-ruling on the A5 wording (2026-11-30): the window states the real reason instead of telling the user to click the map — the user already clicked a feature; what failed is resolving its basin.

## Why

- **A6.** `fetchBasins` requests one page (`limit: 200, offset: 0`) of `GET /api/v1/basins`. `hydromet-multibasin-display` says every returned basin is part of the national overview. Past 200 display-ready basins the list is cut off without any sign: the response carries no total and no next-page field, so the frontend cannot tell a full list from a truncated one.
- **A5.** The river curve window and the station curve window show "请选择流域" when they are opened without a basin id. The page has no basin selector, so the instruction cannot be followed. Both windows open only from a click on a map feature; a missing basin id means the feature's basin could not be resolved. With today's data that state is not reachable (national tiles carry `basin_id`; a station feature carries the basin it was loaded for), so the copy is a defensive state — which is one more reason not to give an instruction there.

## What changes

- `fetchBasins` requests pages of a fixed length with increasing `offset` until a page returns fewer rows than the page length (the only last-page signal this endpoint gives), and returns the pages concatenated in order. The page length stays 200, so the first request is unchanged. A page cap (`BASIN_LIST_MAX_PAGES` = 10, i.e. 2000 basins; today there are a few dozen) bounds the loop against a server or proxy that ignores `offset`; if the cap is reached and the last page is still full, the fetch rejects with an ordinary error (classified "暂不可用", not a shape error). A page that fails or is malformed fails the whole list. Neither case returns the pages already fetched. Rows are de-duplicated by `basin_id` (first occurrence wins), because `offset` paging is not a snapshot: membership of `has_display_product=true` can change between two requests. The rejection goes through the existing basin-list failure path: both phases share one fetch, so the map bootstrap error and the enrichment error are both set and the overview has no basins. The result is cached as one entry, as before; a failed fetch is not cached.
- Copy: river window "未能确定该河段所属流域，暂无预报数据"; station window "未能确定该站点所属流域，暂无数据". Same elements, same test ids, no latest-product / series request issued, as before.
- Spec: `hydromet-multibasin-display` states the paging rule and the cap, and gains one scenario per window for a window opened without a basin.

## Must preserve

- With fewer than one full page of basins (at most 199): one request, same parameters (`limit=200&offset=0&has_display_product=true`), same result, same cache behaviour (one fetch per load for both the bootstrap and the enrichment phase).
- Order of basins: pages in request order, rows in response order (backend orders by `basin_name, basin_id`).
- Shape validation of every page (`validateBasins`); a malformed page fails the whole list with the existing shape-error handling.
- The basin-less windows issue no product or series request.
- A basin-less state is the only one whose copy changes; "暂无 q_down 预报数据" (basin known, no data) and the station window's "等待 GFS/IFS 源解析…" stay.

## Out of scope

- The discovery endpoint (no total / next field added).
- `fetchModels`, which also requests a single page of 200 (reported on #3495; separate decision).
- A basin selector.
- The station click handler's fallback to the first basin when a station feature carries no `basin_id` (`OverviewPage.tsx`): existing, not reachable with today's data, reported.

Fixture level: standard. Risk packs: `pagination-termination`.
