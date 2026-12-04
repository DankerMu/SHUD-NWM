# Design

Change surface: `apps/api/startup_wiring.py` (the `/geo` static mount; two comments in the SPA catch-all), `apps/frontend/public/geo/national-basin-river.geojson`, `scripts/geo/build_national_river_geo.py`, `pyproject.toml` (one lint line), `scripts/basin_retirement/model.py` (one note), tests, three runbooks plus two runbooks that cite a line of `startup_wiring.py`; after review round 1 also one sentence of `docs/runbooks/production-ops/gateway-and-services.md` and the gzip comment in `apps/api/main.py`.

Must preserve: the `/assets` mount and its immutable cache header; the SPA catch-all exactly as it is (`api/*` → 404, a built file → that file with `no-cache`, anything else → `index.html` with `no-cache`, path-traversal guard); the mocked Playwright assertion that `/` makes no request under `/geo/`; `basins_discovery._find_model_dirs` and its tests; the other two notes of the basin retirement tool; `pyshp` / `pyproj` (runtime code uses them); `uv.lock`.

Must add/change: no `/geo` mount; no static geometry in the build output; a request under `/geo/` gets the SPA entry document (200, `text/html`, `Cache-Control: no-cache`); the retirement tool prints two notes.

Governing invariant: after this change nothing live in the repository (dated receipts aside) produces, ships, mounts or reads static national geometry, and the API has no `/geo`-specific route.

Sibling surfaces:
- The `/geo` mount today, by `dist` shape: file present → JSON with `public, max-age=300, must-revalidate`; `geo/` directory present but file absent → 404; `geo/` directory absent → Starlette's `StaticFiles` raises `RuntimeError` on every request (`check_dir=False` only skips the constructor check), i.e. a 500 in production. Consequence for a rollout: a build without `geo/` served by an API process that still has the mount answers 500 under `/geo/` until the API is restarted with this change. No caller exists; the rollout restarts the API anyway.
- An older `dist` on a host keeps the file, and the catch-all serves any built file: until the frontend is rebuilt there, the URL keeps returning the JSON even with the mount gone.
- The reverse proxy on node-27 passes `/` wholesale to the API (`infra/nginx/test.nwm.ac.cn.conf`); no `/geo` location exists.
- `scripts/basin_retirement/run.py` iterates `NOT_DONE_BY_THIS_TOOL` generically; two tests assert its length (`tests/test_node27_retire_basin_apply.py`, `tests/test_node27_retire_basin_dry_run.py`). Reports written earlier embed three notes; they are history.
- `scripts/ci/full_test_durations.json` names the three deleted test files; the sharder tolerates stale and missing names, the entries are removed for tidiness.
- `openspec/specs/national-geo-basin-discovery` constrains only the builder: the capability is retired (`.openspec.yaml` `retire_capabilities: true`, without which `openspec archive` refuses a delta that removes a capability's last requirement).
- `docs/runbooks/object-store-forcing-series-read.md` and `docs/runbooks/production-ops/oncall-sql.md` cite `apps/api/startup_wiring.py:87` (the catch-all's `api/` 404); the line moves by twelve.

Seams under test: the API app built by `_register_static_and_health_routes` over a temporary `dist` (the seam `tests/test_runtime_mode.py` already uses — runs in CI without a frontend build); `tests/test_static_serving.py` over the real built `dist` (local only; skips without a build); the retirement tool's CLI tests.

Required evidence: temporary `dist` without `geo/`: `GET /geo/national-basin-river.geojson` → 200, `text/html`, `no-cache`, the index body (red on the unmodified wiring: `RuntimeError`). Real `dist` after a fresh build: `dist/geo` absent; `/assets` header, client-route fallback, `api/*` 404, traversal, dist-root tests green. Retirement tool: two notes, the remaining words present.

Non-goals: a 404 rule for `/geo/` in the catch-all (would change a shared entrypoint; reported to the owner as an option); the vector-tile river network; serving this build on node-27 (separate go-ahead, already given for the next rollout).

Review focus:
1. The catch-all is byte-for-byte unchanged apart from two comments.
2. Nothing else read the file, imported the builder or depended on the mount.
3. The new pin runs in CI (temporary `dist`) and fails on the old wiring.
4. The three deleted test files tested nothing but the builder.
