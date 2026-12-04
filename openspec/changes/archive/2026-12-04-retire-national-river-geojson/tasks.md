# Tasks

Risk packs: Public API / CLI / script entry — selected (a public static URL, an API mount and a script are removed; evidence: 2.2 tests, 4.1 grep, the blast-radius note). Legacy compatibility / examples — selected (an older `dist` on a host keeps serving the file until rebuilt; external readers; evidence: 4.5 and the proposal). Documentation / migration notes — selected (section 3). Config, Schema, Auth, File IO / path safety (the traversal guard is unchanged and its test kept), Concurrency, Resource limits, Error handling, Release / packaging — not selected: no configuration, format, permission, shared state, error path or dependency changes.

## 1. Deletions (implementer)

- [x] 1.1 Confirm first: no reader of the file or importer of the builder outside the items of this list (`git grep -n -e national-basin-river -e build_national_river_geo -- apps services packages workers scripts tests infra .github pyproject.toml`); `scripts/geo/` and `apps/frontend/public/` hold nothing else. If anything else turns up, stop and report.
- [x] 1.2 Delete `apps/frontend/public/geo/national-basin-river.geojson`, `scripts/geo/build_national_river_geo.py`, the script's per-file lint line in `pyproject.toml`, and `tests/test_national_river_geo.py`, `tests/test_national_geo_scripts.py`, `tests/test_national_basin_geo.py`; their three entries in `scripts/ci/full_test_durations.json`.
- [x] 1.3 `apps/api/startup_wiring.py`: remove the `/geo` mount and its comment; the two comments in the catch-all that name `/geo` no longer do. Nothing else in the function changes.
- [x] 1.4 `scripts/basin_retirement/model.py`: remove the static-geojson note from `NOT_DONE_BY_THIS_TOOL`; `tests/test_node27_retire_basin_apply.py` and `tests/test_node27_retire_basin_dry_run.py` follow (two notes; the words they check). Search for any other assertion on the tuple's length or text.

## 2. Tests (implementer)

- [x] 2.1 `tests/test_static_serving.py`: delete the two geojson tests; the path-traversal test no longer names `/geo/` and keeps its assertion. The HTTP client collapses `..` before sending, so the test never reached the guard: if percent-encoded dot segments (for example `/%2E%2E/%2E%2E/etc/passwd`) do reach the catch-all's `relative_to` guard, use them and say so; if they do not, keep the plain retarget and report what the client sends.
- [x] 2.2 In `tests/test_runtime_mode.py`: new test over a temporary `dist` without a `geo/` directory, written like `test_static_route_facade_preserves_main_frontend_path_monkeypatch` in `tests/test_runtime_mode.py` so that it runs in CI without a frontend build: `GET /geo/national-basin-river.geojson` → status 200, `text/html`, `Cache-Control: no-cache`, the index body. Shown red against the unmodified `startup_wiring.py` (there the mount raises `RuntimeError` for a missing `geo/` directory; with a `dist` that has the file it answers JSON with `public, max-age=300, must-revalidate`).
- [x] 2.3 Must-preserve controls, unchanged and green after a fresh build: the `/assets` cache-header test, the client-route fallback test, the `api/*` 404 test, the traversal test, the dist-root test.
- [x] 2.4 Review round 1: a temporary-`dist` test that `/assets/<file>` answers 304 to `If-None-Match` with its own ETag (the deleted geojson ETag test was the only one through `CacheControlStaticFiles`' conditional path); a test that `apps/frontend/public/geo` does not exist in the repository (pins "no static geometry is shipped"); the gzip comment in `apps/api/main.py` no longer names the static river network.

## 3. Docs (orchestrator)

- [x] 3.1 `docs/runbooks/display-readonly-live-mvt.md`: the bullet about the static river geojson and its builder goes; the history sentence notes the deletion.
- [x] 3.2 `docs/runbooks/production-ops/operating-scope.md`: the notes that point at #3526 say it is retired; the operator instruction to filter / rebuild the static geojson when a basin is retired is marked obsolete (§7.1.1 and the "仍然手工的" list of §7.6, which now has two items); dated tables stay.
- [x] 3.3 `docs/runbooks/production-ops/file-provider-refresh.md`: retirement note where the file is mentioned.
- [x] 3.4 `docs/runbooks/object-store-forcing-series-read.md` and `docs/runbooks/production-ops/oncall-sql.md`: the reference `apps/api/startup_wiring.py:87` becomes a reference to `spa_fallback` by name.
- [x] 3.5 `docs/runbooks/production-ops/gateway-and-services.md`: the sentence about layouts deeper than two levels no longer names "两份 geo builder" (both builders are gone); `docs/runbooks/production-ops/operating-scope.md` §7.2: the reason "不需要 geo 重建" cites the retirement instead of an unfetched file.

## 4. Evidence floor

- [x] 4.1 `git grep -n -e national-basin-river -e build_national_river_geo -- apps services packages workers scripts tests infra .github instructions AGENTS.md CLAUDE.md pyproject.toml`: the only match is the URL in the new `tests/test_runtime_mode.py` test (and the mocked Playwright spec if it names the file); `apps/frontend/public` and `scripts/geo` do not exist.
- [x] 4.2 `cd apps/frontend && pnpm typecheck && pnpm lint && pnpm check:types && pnpm test && pnpm build`; `dist/geo` does not exist after the build; the mocked Playwright spec `e2e/m11-routes.mocked.spec.ts` green.
- [x] 4.3 After that build: `uv run pytest -q -rs tests/test_static_serving.py` all PASSED, none skipped. `uv run ruff check --no-cache .`; `uv run pytest -q tests/test_node27_retire_basin_apply.py tests/test_node27_retire_basin_dry_run.py tests/test_basins_discovery.py tests/test_runtime_mode.py`; entropy-audit tests; hard gate failing 0; markdown lint on the touched docs; `openspec validate --specs --strict --no-interactive` after archive.
- [ ] 4.4 CI: frontend lanes (build, every mocked E2E shard) and every shard of Unit Tests (full) green.
- [ ] 4.5 node-27: the Python test files of 4.3 in a throwaway worktree (static-serving skips there without a `dist`), receipt on the PR. When this build is served on node-27 (rollout with its own go-ahead): `dist/geo` is gone and `/geo/national-basin-river.geojson` returns the SPA page.

## 5. After archive (orchestrator)

- [x] 5.1 `openspec archive` removes `openspec/specs/national-geo-basin-discovery/` (the change carries `retire_capabilities: true`); confirm with `ls openspec/specs` that it is gone, then run the final `openspec validate --specs`.
