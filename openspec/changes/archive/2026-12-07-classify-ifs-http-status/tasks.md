# Tasks

Risk packs:
- Error handling / rollback / partial outputs — selected: the whole change is error classification and what follows from each class (tests 2.1–2.5).
- Config / public API — selected: two `IFSAdapterConfig` fields and one exception class are removed (2.7).
- Legacy compatibility / examples — selected: the manifest's policy identity must not change (design.md "Why the identity keeps a key"; test 2.6); existing tests that pinned the wait are rewritten, not deleted (2.7).
- Schema / columns / units / field names — selected: error codes written to `met.forecast_cycle.error_code` (`POLL_TIMEOUT` no longer produced for IFS), discovery `status` values (2.3, 2.4).
- Concurrency / shared state / ordering — selected: `_IFS_SOURCE_COOLDOWN_UNTIL` is module state; every new test resets it and asserts on it explicitly (2.3).
- Auth / secrets — selected: the SAS-token request and URLs that carry a token; messages go through `_safe_text` (2.5).
- Documentation / migration notes — selected: two capability specs change; the implementer greps docs for wording that describes the IFS polling wait and reports it (1.6).
- File IO / path safety, Resource limits, Release / packaging — not selected: no new file, no new dependency; the 403 branch stops deleting the stored key, covered by 2.3.

## 1. Implementation (implementer)

- [x] 1.1 Rules 1–2: one status reader for urllib and `requests` errors, one classification helper; delete `_looks_like_slow_down_text` and `_is_slow_down`.
- [x] 1.2 Rules 3–5: `_download_url` and `_download_with_retries` use the helper; the client is built outside the classified `try` and a non-adapter error from building it becomes `NetworkDownloadError`.
- [x] 1.3 Rule 6: `_download_entry` is one round without sleeping, with the final-error table; delete `_bounded_wait` and `PollingTimeoutError`.
- [x] 1.4 Rule 7: discovery continues after a forbidden mirror; end state as specified.
- [x] 1.5 Rule 8: remove `poll_interval_seconds` and `max_wait_seconds` from `IFSAdapterConfig` and `as_data_source_config`; `source_policy_identity` keeps `"max_wait_seconds": 14400.0` through a named constant with the comment rule 8 asks for.
- [x] 1.6 Grep the repository (code, `docs/`, `infra/`, `scripts/`, `config/`, `schemas/`) for the removed names used with IFS and for prose describing an IFS in-command polling wait; fix code hits, report doc hits (the orchestrator edits docs). No change to the GFS adapter, the CLI, the node-27 runner or any unit file.

## 2. Tests (implementer)

Real-path tests use the local `Mirror` server and `route_sources` of `tests/test_ifs_adapter_read_timeout.py` (127.0.0.1 only, real `ecmwf-opendata` → `multiurl` → `requests`). The helper has to grow: per endpoint (`.index` GET, data GET, a `/token` route) a chosen status, reason phrase and headers, and a request count per endpoint. `route_sources` replaces a source name by a URL, which leaves `use_sas_token` false, so the token tests build the client the way `_silent_token_client` in that file does (an unknown `sas_known_key` plus `sas_custom_url=<mirror>/token`); in the `_download_entry` token test the client construction for the azure source is patched to that. A token request must never succeed in a test: with a token the azure data URL would leave 127.0.0.1. Real-path adapters set `adapter.downloader = functools.partial(adapter._download_url, clip=False)` as the #3531 tests do (no `cdo`). Cases that go through `download_plan` to `raw_complete` need bytes that pass verification (a `GRIB` prefix); cases that only need the per-file outcome call `_download_entry` and assert the file-level result. Each sub-item of 2.3 says in its test name or a comment which of the two it uses. They go to a new file `tests/test_ifs_adapter_http_status.py`; shared helpers are reused the way `tests/test_ifs_adapter_resume.py` reuses those of `tests/test_ifs_adapter.py`. Sleeps are recorded by an injected `sleeper`; the clock is injected. Each test starts with an empty `_IFS_SOURCE_COOLDOWN_UNTIL`.

New behaviour — each shown red against the unmodified code first:

- [x] 2.1 `_download_url`, status on the `.index` GET and, separately, on the data GET: 404 → `FileUnavailableError`; 403 → `ForbiddenSourceError`; 429 with `Retry-After: 7` → `RateLimitedError` with `retry_after_seconds == 7`; 503 with reason "Slow Down", with reason "Backend Busy" and with an empty reason → `RateLimitedError` each; 503 with `Retry-After: 7` → 7; 500 → `NetworkDownloadError`.
- [x] 2.2 `_download_with_retries` on the real path: 404, 403, 429, 503 → exactly one `.index` request to the mirror, no sleep; 500 → `1 + max_retries` requests with the backoff sleeps, then `NetworkDownloadError`.
- [x] 2.3 `_download_entry` / `download_plan` with two or more local mirrors:
  - first mirror 404, 403, 429 or 503, second delivers → `downloaded`, the first mirror got exactly one request for that file, no sleep;
  - 429 with `Retry-After: 7200` on the first mirror → its cooldown entry is clock + 7200; with `Retry-After: 7` → clock + `rate_limit_cooldown_seconds`; the next file of the same pass sends no request to it;
  - every mirror 404 → the file fails, cycle `failed_download`, `error_code == "HTTP_404"`, each mirror got exactly one request, no sleep, `download_plan` returns without raising;
  - every mirror 429 → `RATE_LIMITED`, the message contains "rate limited" and every mirror's name, no sleep; a second file attempted in the same process (every mirror cooling, nothing asked) → `RATE_LIMITED`, the message names the mirrors, zero requests;
  - every mirror 403 → `HTTP_403`, and a file that was on the key before the pass is still there with the same bytes (nothing deleted);
  - precedence, one test per row with three mirrors: 404 + 403 + connection refused → `NETWORK_ERROR`; 429 + 429 + connection refused → `NETWORK_ERROR`; 404 + 403 + 429 → `RATE_LIMITED`; 404 + 403 + 403 → `HTTP_404`.
- [x] 2.4 Discovery through `discover_cycles` on the real path: every mirror 404 → `status=unavailable`, `classifier=unavailable`, no cycle row; first mirror 403, second has the file → `available=true`, attempts show `forbidden` then `discovered`; every mirror 403 → `status=forbidden`, `retryable=false`; 403 + 404 → `unavailable`; 404 + connection refused → `probe_failed`; every mirror 429, and every mirror 503 "Backend Busy" → `rate_limited`, and `_IFS_SOURCE_COOLDOWN_UNTIL` is still empty afterwards (discovery does not cool mirrors, as today).
- [x] 2.5 Token endpoint (Azure source routed to the local server): the token request answers 403, 404, 429, 503 "Service Unavailable" and 503 "Backend Busy" → `_download_url` raises `NetworkDownloadError` each time (not forbidden, not unavailable, not rate limited); through `_download_entry` with a second mirror that delivers: the file is `downloaded`, there is no cooldown entry for azure, and the token endpoint got `1 + max_retries` requests. The error message contains no token and no query string.
- [x] 2.6 Identity and config (the test first removes every environment key that feeds the identity — `IFS_CYCLE_HOURS_UTC`, `IFS_FORECAST_START_HOUR`, `IFS_FORECAST_END_HOUR`, `IFS_FORECAST_RESOLUTION_SEGMENTS`, `IFS_OPEN_DATA_SOURCE`, `IFS_OPEN_DATA_FALLBACK_SOURCES`, `NHMS_DOWNLOAD_BBOX_*` — so that it means the same on node-27; the literals are computed at the commit the branch starts from, before any code change, and the report names commit and command; a comment says that a changed literal is a rollout decision, for whichever identity field): `identity["max_wait_seconds"] == 14400.0` and is a `float`; for a default-config adapter and a fixed cycle, `_stable_digest(source_policy_identity(...))` equals a literal computed with the unmodified code before the change (the test pins the literal; the report shows the command that produced it), and `source_object_identity["manifest_digest"]` of the manifest `build_manifest` returns for that cycle with nothing on disk equals a literal obtained the same way. `as_data_source_config()` has no `max_wait_seconds` / `poll_interval_seconds` key; `IFSAdapterConfig(max_wait_seconds=0)` and `IFSAdapterConfig(poll_interval_seconds=0)` raise `TypeError`. Mutation: drop the entry from the identity → red.
- [x] 2.8 With #3533: pass 1 — the first k keys deliver, key k+1 answers 404 on every mirror → `failed_download` / `HTTP_404`, the progress file records k keys. Pass 2 — the mirror now delivers key k+1 → the downloader path fetches n − k keys only, cycle `raw_complete`.

Must-preserve controls:

- [x] 2.7 Existing tests. Remove the two config arguments wherever they are passed to `IFSAdapterConfig` (`tests/test_ifs_adapter.py` including the `build_adapter` helper, `tests/test_e2e_ifs.py`, `tests/test_ifs_adapter_read_timeout.py`); `OrchestratorConfig(poll_interval_seconds=…)` in other files is a different class and stays. Rewrite, keeping each test's subject:
  - `tests/test_orchestration_chain.py::test_sibling_poll_interval_configs_are_untouched_by_the_orchestrator_floor` → the `IFSAdapterConfig` line goes (the field no longer exists) and the docstring says so; the GFS line stays;
  - `test_download_plan_polling_timeout_records_failure` (renamed `test_download_plan_every_mirror_unavailable_records_http_404`) → every mirror not available records `HTTP_404`, no sleep;
  - `test_all_sources_rate_limited_sleeps_once_before_failure` (renamed `test_all_sources_rate_limited_fails_without_sleeping`) → no sleep, `RATE_LIMITED`;
  - `test_discover_cycles_forbidden_source_remains_non_retryable` → every mirror forbidden is `forbidden` / `retryable=false`, and every mirror was probed;
  - `test_http_503_or_slowdown_text_switches_mirror` → status cases stay (urllib 503, `requests` 503, any reason); the case that carries "503 SlowDown" only as message text on an exception without a status becomes a network-error case (retried, then the next mirror, no cooldown).
  Every other test in those files passes without a change to its assertions; list any that needed one in the report.
- [x] 2.9 A read stall on `.index` and on data, a refused connection and a token request that never answers still end as `NetworkDownloadError` without a cooldown entry, and are retried with the configured backoff. Pinned by: `tests/test_ifs_adapter_http_status.py::test_network_error_is_retried_with_backoff_then_fails_without_cooldown` (`.index` stall, refused connection) and the refused rows of `test_download_plan_final_error_precedence`; `tests/test_ifs_adapter_read_timeout.py::test_stalled_mirror_fails_over_to_next_source_without_cooldown` (data stall) and `::test_silent_sas_token_endpoint_surfaces_as_network_error_in_download_url` (token request that never answers is a network error); the retry and the missing cooldown entry for a token error are pinned by `tests/test_ifs_adapter_http_status.py::test_token_request_error_is_retried_then_the_next_mirror_without_cooldown`.
- [x] 2.10 Mutations, each shown red and reverted:
  - handle `OSError` before the status in `_download_url` → 2.1 fails for 404 / 403 / 429;
  - 503 only when the reason phrase matches → the "Backend Busy" and empty-reason cases fail;
  - build the client inside the classified `try` → 2.5 fails;
  - re-raise on 403 in `_download_entry` → the 403 mirror-switch case of 2.3 fails;
  - return at the first forbidden mirror in discovery → the "first mirror 403, second has the file" case of 2.4 fails;
  - put 404 above rate limited in the final-error table → the `404 + 403 + 429` row of 2.3 fails;
  - put rate limited above network error → the `429 + 429 + connection refused` row fails;
  - delete the stored key on 403 → the "every mirror 403" case fails.

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate --specs --strict --no-interactive` passes after archive. In the archive push the orchestrator rewords the Purpose of `openspec/specs/ifs-data-adapter/spec.md` (it still says "polling") and retitles the four scenarios listed in proposal.md.
- [x] 3.2 Local: `tests/test_ifs_adapter.py`, `tests/test_ifs_adapter_http_status.py`, `tests/test_ifs_adapter_read_timeout.py`, `tests/test_ifs_adapter_resume.py`, `tests/test_e2e_ifs.py`, `tests/test_download_bbox_clip.py`, `tests/test_node27_download_cycles.py`, and every other test file that imports `workers.data_adapters.ifs_adapter` or `workers.data_adapters.cli`, green; mutations shown red.
- [ ] 3.3 node-27: the same test files in a temporary worktree, green; receipt on the PR.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [ ] 3.5 Deployment to node-27 needs the owner's go-ahead and is not part of this PR. Until then production keeps today's behaviour.
