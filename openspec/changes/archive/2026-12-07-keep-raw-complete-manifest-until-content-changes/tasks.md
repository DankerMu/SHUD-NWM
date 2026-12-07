# Tasks

Rules 1–6 and the case table are in design.md.

Risk packs:
- State / idempotency — selected: the trust decision and the two write decisions (2.1–2.9).
- File IO / storage — selected: when `manifest.json` is replaced and when it is not, observed on a filesystem-backed store (2.2, 2.5, 2.6, 2.8).
- Error handling / partial outputs — selected: unreadable or missing stored manifest; the added `exists` / `load_manifest` calls (2.5, 2.6, 2.10).
- Legacy compatibility — selected: new cycles and every other status write as today; existing tests unchanged (2.8, 2.11).
- Schema / identity — selected: identity and policy digests unchanged; the comparison of rule 3 is by `_stable_digest` (2.9, 2.12).
- Documentation — selected: two capability specs, two comments.
- Public API / CLI, Config, Concurrency, Auth / secrets, Resource limits — not selected: no entrypoint, knob, lock, credential or limit changes.

## 1. Implementation (implementer)

- [x] 1.1 Rules 1–2 in `IFSAdapter.build_manifest` and `GFSAdapter.build_manifest`.
- [x] 1.2 Rule 3 in both adapters' `_refresh_manifest_source_object_identity` (GFS: the write goes through `_persist_manifest_metadata` as today).
- [x] 1.3 Rule 6: the two comments.

## 2. Tests (implementer)

"Production order" = one command is `build_manifest(cycle)` followed by `download_plan(manifest)`, on the same adapter configuration, with a repository whose upsert preserves `raw_complete` as `packages/common/met_store.py` does (`tests/test_ifs_adapter_resume.py` has `RealUpsertRepository` for IFS; GFS needs the equivalent). The object store is filesystem-backed under `tmp_path`, so that the manifest file can be `stat`ed. Each test below exists for IFS and for GFS unless it says otherwise (GFS: the cloud-mirror test adapter uses a repository that does not preserve `raw_complete`, so these tests need their own preserving repository; the idx path needs the existing cdo patch); new tests go into new files (`tests/test_ifs_adapter_manifest_persistence.py`, `tests/test_gfs_adapter_manifest_persistence.py`) unless an existing file is the better home — say which and why. Fetches are counted through the adapter's injected downloader / fake client; no network.

New behaviour — each shown red against the unmodified adapters first:

- [x] 2.1 A file changed after completion: first command completes the cycle; one raw file is replaced by different bytes of the same size; second command → that file is fetched again and holds the upstream bytes, every other file is `already_done`, the plan does not return `already_done` for the changed file, the row is `raw_complete`, and the stored manifest's observation for that file is the checksum of the bytes now on disk. (Unmodified: `already_done`, the changed bytes stay and are recorded.)
- [x] 2.2 Nothing changed: second command → the plan is `already_done`, no fetch, and `manifest.json` has the same `st_ino`, `st_mtime_ns` and bytes as before the command. GFS: the stored manifest still carries the `idx_selectors` the first command recorded (the fixture must download through the idx path so that they exist). (Unmodified: the inode changes.)
- [x] 2.3 Policy differs: after completion the adapter is rebuilt with one more forecast hour (same store, same repository); second command → every file is fetched again, including the added hour; the stored manifest carries the new `source_policy`; third command → `already_done`, no fetch, manifest file not replaced. (Unmodified: second command fetches the added hour only.)
- [x] 2.5 Stored manifest unreadable (replaced by bytes that are not JSON): the command → `build_manifest` leaves the file as it is (checked right after `build_manifest`, before `download_plan`), every file is fetched again, the stored manifest is valid afterwards and describes the files; the next command is `already_done`. (Unmodified: overwritten, nothing fetched.)
- [x] 2.10a `_refresh_manifest_source_object_identity` directly, with a store that counts writes: stored identity equal → no write. (Unmodified: the refresh always writes.)

Controls — green before and after (each is the target of a mutation in 2.13):

- [x] 2.4 One raw file deleted after completion: only that file is fetched; the stored manifest's observation for it matches the bytes on disk; the other files are not fetched.
- [x] 2.6 Stored manifest deleted after completion: the command writes it again, fetches nothing, returns `already_done`.
- [x] 2.7 Row `raw_complete` whose `manifest_uri` differs from the URI `build_manifest` computes, with a manifest object already present at the key `build_manifest` computes: `build_manifest` replaces it (the inode changes).
- [x] 2.8 Statuses other than `raw_complete`, parametrised over no row, `discovered`, `downloading`, `failed_download` and `canonical_ready`, with a manifest object already present: `build_manifest` replaces it (the inode changes). And without a repository: the same.
- [x] 2.9 First completion from an empty store: the stored manifest at the end has, for every entry, the observation of the bytes on disk (`status: present`, checksum, size), and its identity equals `source_object_identity` computed afterwards.
- [x] 2.2a (review round 1) `build_manifest` on a complete cycle: the manifest file is not replaced, the repository receives exactly one more cycle upsert, with `status="discovered"` and the returned manifest's `manifest_uri`; the row stays `raw_complete`; the returned manifest equals the one the first build returned apart from `source_object_identity`, which describes the bytes on disk.
- [x] 2.2b (review round 1) The cycle read fails in `build_manifest`: the repository's error propagates, no manifest object is written, no upsert is made.
- [x] 2.10 `_refresh_manifest_source_object_identity` directly, with a store that counts writes: stored identity different → one write; no stored object → one write; stored object unreadable → one write; stored manifest without `source_object_identity` → one write.
- [x] 2.11 Every existing test of `tests/test_ifs_adapter.py`, `tests/test_ifs_adapter_resume.py`, `tests/test_ifs_adapter_http_status.py`, `tests/test_ifs_adapter_mirror_order.py`, `tests/test_ifs_adapter_delivery_record.py`, `tests/test_ifs_adapter_read_timeout.py`, `tests/test_gfs_adapter.py`, `tests/test_e2e_ifs.py`, `tests/test_download_bbox_clip.py` passes with its assertions unchanged. If one needs a change, STOP and report it.
- [x] 2.12 `test_source_policy_identity_and_manifest_digest_are_unchanged` is not edited (only the comment above it, rule 6) and passes.
- [x] 2.13 Mutations, each shown red and reverted (sha checked), for IFS and for GFS; name the failing assertion:
  - `build_manifest` always writes → 2.2 fails (inode), 2.1 fails;
  - `build_manifest` skips the write whenever the object exists, whatever the row → 2.8 fails;
  - skip for every status the upsert preserves → 2.8's `canonical_ready` case fails;
  - skip without the `exists` check → 2.6 fails;
  - skip without comparing `manifest_uri` → 2.7 fails;
  - the refresh always writes → 2.2 fails (inode);
  - the refresh never writes when a stored manifest exists → 2.1, 2.2, 2.3, 2.4, 2.9 and 2.10 fail (the write at the end of the first completion is suppressed too, so they fail before the assertion a later command would reach);
  - the refresh compares the whole manifest instead of the identity → GFS 2.2 fails (inode: the stored manifest has selectors the in-memory one lacks);
  - (review round 1) the skip branch returns the manifest before the upsert → 2.2a fails (upsert count);
  - the refresh treats an unreadable stored manifest as "equal" → 2.10 fails (both adapters) and IFS 2.5 fails (GFS 2.5 does not: the per-file write has replaced the file before the refresh runs).

## 3. Docs and spec (orchestrator)

- [x] 3.1 Spec deltas: `specs/ifs-data-adapter/spec.md`, `specs/gfs-data-acquisition/spec.md`.
- [x] 3.2 Archive in the last push; `openspec validate --specs --strict --no-interactive`.

## 4. Evidence floor

- [x] 4.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate keep-raw-complete-manifest-until-content-changes --strict --no-interactive` before archive and `openspec validate --specs --strict --no-interactive` after it.
- [x] 4.2 Local: the test files of 2.11, the two new files, `tests/test_e2e.py`, `tests/test_node27_download_cycles.py`, `tests/test_node27_raw_retention.py`, `tests/test_source_cycle_raw_manifest.py`, `tests/test_raw_manifest_readiness_scope.py`, `tests/test_orchestration_chain.py`, `tests/test_era5_adapter.py`, the scanner guards and every `tests/test_entropy_audit_*.py`.
- [ ] 4.3 node-27: the adapter test files in a temporary worktree, green, plus the grib-marked IFS e2e; receipt on the PR.
- [ ] 4.4 CI: every shard of Unit Tests (full) green.
- [ ] 4.5 Deployment to node-27 (authorised by the owner on 2026-12-07 as part of the IFS download batch) is not part of this PR. After it: the `manifest.json` of the latest complete cycle of each source keeps its mtime across ticks, and its `manifest_digest` is the one from before the deployment.
