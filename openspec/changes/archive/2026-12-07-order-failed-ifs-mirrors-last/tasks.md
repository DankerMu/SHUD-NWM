# Tasks

Risk packs:
- Error handling / partial outputs — selected: the order of mirror attempts after a failure, and that nothing is excluded (tests 2.1–2.5).
- Concurrency / shared state / ordering — selected: new per-instance state next to module-level cooldown state; the two must not touch (2.7, 2.8).
- Legacy compatibility / examples — selected: existing mirror-switch, cooldown, read-timeout and resume tests keep their assertions (2.10).
- Documentation — selected: the spec's mirror-order and retry scenarios are corrected.
- Config, Schema, Auth, File IO, Resource limits, Release — not selected: no knob, no field, no file, no dependency.

## 1. Implementation (implementer)

- [x] 1.1 Rules 1–4 in `workers/data_adapters/ifs_adapter.py`: the instance list `_network_failed_sources`, the listing in the `NetworkDownloadError` branch of `_download_entry` with its WARNING (fixed phrase of rule 2), the walk order generated from `config.sources()`. No change to discovery, the cooldown code, `config.sources()`, the CLI or the GFS adapter.

## 2. Tests (implementer) — new file `tests/test_ifs_adapter_mirror_order.py`

Injected `downloader` with a per-mirror script and a call log (as `tests/test_ifs_adapter.py` does), plus one real-path test with the local `Mirror` helper. Each test starts with an empty cooldown table and a new adapter instance unless it says otherwise. `download_plan` returns at the first file no mirror delivered; a test that needs "the next file" after such a failure calls `_download_entry` again on the same instance (or runs a second pass), and a test that needs a cooling mirror writes `_IFS_SOURCE_COOLDOWN_UNTIL` directly.

New behaviour — each shown red against the unmodified code first:

- [x] 2.1 Two mirrors, the first fails every attempt with a network error, the second delivers; a manifest of 3 files and, on a new instance, one of 6 files: file 1 gets `1 + max_retries` attempts on the first mirror and is delivered by the second; every later file asks the second mirror first and is delivered by it; the first mirror's attempt count is `1 + max_retries` for both manifest sizes; all files `downloaded`, cycle `raw_complete`.
- [x] 2.2 The same on the real path: a `Mirror` that never answers as first source, a healthy one second, 3 files and, on a new instance, 6 files → the silent mirror received requests for the first file only, the same number for both sizes.
- [x] 2.3 Not excluded: the first mirror fails file 1 (listed); for file 2 the second mirror fails with a network error and the first one now delivers → file 2 is `downloaded` from the first mirror, after the second was tried.
- [x] 2.4 No re-admission: the first mirror fails file 1 (listed); for file 2 the second mirror answers 404 and the first one delivers; file 3 → the second mirror is asked before the first.
- [x] 2.5 Order of listing, three mirrors A, B, C: file 1 — A answers 404, B fails with network errors (list `[B]`), C delivers; file 2 — A fails with network errors (list `[B, A]`), C delivers; file 3 → the walk is C, B, A (C made to fail so that all three are asked).
- [x] 2.6 The pinned `ecmwf`, sources set explicitly in the test config (`preferred_source="aws"`, `fallback_sources=("azure", "google", "ecmwf")`, not from the environment): the three cloud mirrors fail file 1 with network errors and ecmwf delivers it → the next file asks ecmwf first. Separately, on a new instance: every mirror fails a file with network errors → the file fails with `NETWORK_ERROR` as today, each mirror got `1 + max_retries` attempts, `_network_failed_sources` is the configured order, and the next `_download_entry` call on that instance walks the mirrors in the order of `_network_failed_sources`. And a variant in which the listing order differs from the configured one (aws answers 404 on the first file, azure and google fail with network errors, ecmwf delivers; then every mirror fails the next file): the list ends as azure, google, aws, ecmwf and the next call walks in that order.
- [x] 2.13 A mirror that is cooling and listed, placed first in the configured order, is walked last once the clock has passed its cooldown (red before the change: the unmodified code asks it first).
- [x] 2.9 Log: exactly one WARNING containing the fixed phrase per listed mirror per instance, naming the mirror; its text contains neither "rate limit" nor "cooldown" (case-insensitive). The existing per-failure WARNING is still emitted.

Must-preserve controls (green before and after; the mutations of 2.11 show they have teeth):

- [x] 2.7 What does not list a mirror: 404, 403, 429 / 503 (the mirror cools instead), checksum mismatch, an oversize file, a store error, a `cdo` error → the list stays empty, and the next `_download_entry` call asks that mirror in its configured place (unless it is cooling).
- [x] 2.8 Apart from the cooldown: after a network failure `_IFS_SOURCE_COOLDOWN_UNTIL` has no entry for the mirror; a listed mirror is not counted as rate limited — with the first mirror listed, a file that every mirror answers 404 for ends as `HTTP_404`, not `RATE_LIMITED`; a mirror that is cooling and listed is skipped while it cools (the other mirror answers 404 so that the walk reaches it: the file ends as `RATE_LIMITED` and the cooling mirror got no request).
- [x] 2.12 Scope: a new `IFSAdapter` instance built after a listing starts from the configured order; `config.sources()` and `source_policy_identity(...)` are the same before and after a listing; `discover_cycles` on an instance with a listed mirror probes in the configured order and a failed probe lists nothing; with `adapter.config` replaced by one that no longer names a listed mirror, the walk is the new `config.sources()` (every configured mirror fails the file, so the walk runs to its end and the unconfigured name is shown not to be asked).
- [x] 2.10 Existing tests of `tests/test_ifs_adapter.py`, `tests/test_ifs_adapter_http_status.py`, `tests/test_ifs_adapter_read_timeout.py`, `tests/test_ifs_adapter_resume.py`, `tests/test_e2e_ifs.py`, `tests/test_download_bbox_clip.py` pass without a change to their assertions (the fixture review read them: none counts on a mirror being asked first again after it exhausted its retries). If one fails all the same, stop and report it instead of editing it.
- [x] 2.11 Mutations, each shown red and reverted: skip a listed mirror instead of walking it last (2.3 fails); ask a listed mirror although it cools (2.8 fails); walk a listed name that is no longer configured (2.12 fails); remove the mirror from the list when it delivers (2.4 fails); list in configured order instead of listing order (2.5 fails); keep `ecmwf` behind listed mirrors (2.6 fails); list on 404 (2.7 fails); write the cooldown table on a network failure (2.8 fails); count a listed mirror as rate limited (the `HTTP_404` case of 2.8 fails); keep the list in module state (2.12 fails).

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.2 Local: the IFS test files named in 2.10 plus the new one, `tests/test_node27_download_cycles.py`, the scanner guards (`tests/test_status_literal_scan.py`, `tests/test_status_vocab_parity.py`, `tests/test_import_layering_guard.py`, `tests/test_role_boundary_static.py`, `tests/test_any_ratchet.py`, `tests/test_facade_name_resolution.py`, `tests/test_resolve_surface_guard.py`, `tests/test_path_canonicalization_family_guard.py`, `tests/test_retry_accounting_ast_guard.py`, `tests/test_time_helper_consolidation.py`, `tests/test_source_scoped_dispatch.py`, `tests/test_ci_shard_tests.py`, all `tests/test_entropy_audit_*.py`), green; mutations shown red.
- [ ] 3.3 node-27: the same test files in a temporary worktree, green; receipt on the PR.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [ ] 3.5 Deployment to node-27 needs the owner's go-ahead and is not part of this PR.
