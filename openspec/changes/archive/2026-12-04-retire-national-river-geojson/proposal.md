# Retire the national river GeoJSON, its builder and the `/geo` static mount

Issue #3526 (Epic #3217). Owner decision 2026-12-04: retire all three.

## Why

`apps/frontend/public/geo/national-basin-river.geojson` (8.85 MB) ships with every frontend build and has no reader: the national river network is drawn from vector tiles, and since #3510 the page makes no request under `/geo/` (pinned by a mocked Playwright case). Its builder `scripts/geo/build_national_river_geo.py` writes only that file, three test files test only the builder, and the API's `/geo` static mount exists only to serve it.

## What changes

- Delete the file (and with it `apps/frontend/public/`, which holds nothing else), the builder (and `scripts/geo/`), the builder's lint line in `pyproject.toml`, and the three test files that test only the builder.
- API: remove the `/geo` mount from `apps/api/startup_wiring.py`. The SPA catch-all is not changed. A request under `/geo/` is then answered like any other path that names no built file: the SPA `index.html` with status 200 — not a 404. (The issue text predicted a 404; that was wrong. A 404 would need a new rule in the catch-all, which this change does not add.)
- `tests/test_static_serving.py`: the two tests of the geojson go; the path-traversal test moves off the `/geo/` prefix. A new temporary-`dist` test in `tests/test_runtime_mode.py` (runs in CI without a frontend build) pins what a request under `/geo/` now gets.
- Basin retirement tool: the note "The static geojson of the frontend is not filtered…" goes from `NOT_DONE_BY_THIS_TOOL` (there is no such file any more), with its assertion.
- Docs: current descriptions and the operator step that told people to filter / rebuild the file.
- Spec: the capability `national-geo-basin-discovery` constrains only the builder and is removed; `frontend-production-readiness` gains a scenario for the absence of shipped static geometry.

## Must preserve

- `/assets` mount and its cache header; the SPA fallback for client routes; `api/*` 404; path-traversal protection.
- The mocked Playwright assertion that loading `/` makes no request under `/geo/`.
- `workers/model_registry/basins_discovery._find_model_dirs` and its own tests (the builder mirrored its rule; nothing is shared).
- The other two notes of the basin retirement tool and everything else it prints or writes.
- `pyshp` / `pyproj` dependencies (runtime code and tests use them); `uv.lock` untouched.

## Blast radius and what is not known

A public static URL stops serving data once this build is served on node-27 (a separate rollout). Nothing in the repository, in node-27's user cron / user units / home scripts, or in the display API's own log reads it; the reverse proxy's access logs are not readable without root, so an external reader of the URL cannot be ruled out (`sudo zgrep -c national-basin-river /var/log/nginx/access.log*` on node-27 would tell). Such a reader would receive the SPA page instead of JSON. During a rollout, a build without `geo/` behind an API process that still has the mount answers 500 under `/geo/` until the API restarts (see `design.md`).

`design.md` carries the sibling surfaces (including what the mount does for each shape of `dist`) and the review focus. `.openspec.yaml` sets `retire_capabilities: true`: the capability `national-geo-basin-discovery` loses its only requirement and is removed.

## Triage

```text
Issue type: refactor
Fixture level: expanded
Upstream suggested level: expanded (agree)
Blast radius: an external reader of the public URL gets the SPA page; a static-serving regression for /assets or client routes
Selected risk packs: Public API / CLI / script entry; Legacy compatibility / examples; Documentation / migration notes (reasons in tasks.md)
Evidence floor: tasks.md section 4
```
