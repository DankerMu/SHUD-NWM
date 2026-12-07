# Tasks

Rules 1–8 are in design.md.

Risk packs:
- Public API / CLI — selected: one key added to the IFS success JSON; the other keys and the other paths unchanged (2.9).
- File IO / path safety / overwrite — selected: a new file in the raw cycle directory, merged across passes, never overwritten after a failed read (2.2–2.5).
- Schema / field names — selected: the sidecar's shape and the new result field (2.1, 2.2).
- Auth / permissions / secrets — selected: labels only; a SAS-bearing URL never reaches the sidecar or stdout (2.8).
- Error handling / partial outputs — selected: sidecar failures never change a download (2.5, 2.6); the record does not depend on the progress file (2.10).
- Legacy compatibility — selected: identity digests, manifest, progress file, other adapters' use of `DownloadFileResult` (2.7, 2.11).
- Documentation — selected: spec requirement; the runbook line that counts files in a raw cycle directory (4.2).
- Concurrency — not selected: one writer per source under the runner's lock, as for the progress file. Config, Resource limits, Release — not selected: no knob, one small JSON per cycle, no dependency.

## 1. Implementation (implementer)

- [x] 1.1 Rule 1: `DownloadFileResult.source` in `workers/data_adapters/base.py`; `_download_entry` sets it on the `downloaded` result.
- [x] 1.2 Rules 2–6: constant, schema id, read / write helpers next to the progress-file helpers, the merge-and-write in `download_plan`'s `downloaded` branch. No change to `build_manifest`, the identity functions, the progress-file code, `verify_manifest`.
- [x] 1.3 Rule 7: `delivered_by` in `workers/data_adapters/cli.py::_download_ifs`.

## 2. Tests (implementer) — new file `tests/test_ifs_adapter_delivery_record.py`

Scripted mirrors and the object store on `tmp_path`, as `tests/test_ifs_adapter_mirror_order.py` does (import its helpers and those of `tests/test_ifs_adapter_resume.py` / `tests/test_ifs_adapter_http_status.py`; do not copy or change them). No real sleep, nothing leaves 127.0.0.1, cooldown table empty before and after each test.

Harness facts the tests depend on (design.md "Seams under test"):
- A second pass finds files already done only with `RealUpsertRepository` (`tests/test_ifs_adapter_resume.py`) passed through `build_adapter(repository=...)`; with the plain fake it fetches everything again.
- The scripted downloader of the mirror-order file returns different bytes per mirror. Identity and manifest comparisons (2.7) need a downloader whose bytes depend on the file only, and deep copies of anything read from a manifest object before the next `download_plan`.
- Store failures are injected by patching `LocalObjectStore` methods on the class and letting every key but the sidecar's through, as `patch_progress_write` does for the progress file.

New behaviour — each shown red against the unmodified code first:

- [x] 2.1 Label of the delivering mirror, one case per way the first mirror fails to deliver: 404, 403, network error (retries exhausted), skipped because it is cooling → the file's result has `source == <second mirror>` and the sidecar record for that `local_key` is exactly `{source: <second mirror>, checksum: <sha256 of the delivered bytes>, size_bytes: <len>}`. A file delivered by the first mirror records the first mirror.
- [x] 2.2 Shape: after a complete cycle the sidecar document equals `{"schema": "nhms.ifs.delivery.v1", "source_id": "IFS", "cycle_time": manifest.cycle_time.isoformat(), "files": {...}}` with one record per fetched file, and it still exists while the progress file is gone (rule 8 of #3533). With two variables configured (several manifest entries per file) the sidecar has one record per file and was written once per file.
- [x] 2.3 Merge across passes: pass 1 downloads files 1–2 from mirror A and fails file 3; pass 2 (new adapter instance, A now failing, B delivering) downloads file 3 → the sidecar holds A for files 1–2 and B for file 3; the records of files 1–2 are equal to what pass 1 wrote. Separately, still on the unfinished cycle (after a failed pass no prior identity is trusted and the progress record no longer matches): a file whose bytes on disk were changed between the passes is fetched again and its record replaced.
- [x] 2.4 Existing sidecar that is not valid for this cycle (not JSON; not UTF-8; a JSON list; wrong schema id; another `cycle_time`; `files` not an object) → exactly one WARNING about it, and after the pass the sidecar holds this pass's records only. A valid sidecar with malformed records (not a dict; empty `source`; `size_bytes` a bool or a string) → those are dropped, the others kept.
- [x] 2.5 Read failure, two cases (`exists` raises `ObjectStoreError` for the sidecar key; `read_bytes_limited` raises it): exactly one WARNING, the sidecar's bytes are unchanged after the pass, no write of the sidecar key was attempted, every file is `downloaded` and the cycle `raw_complete`.
- [x] 2.6 Write failure on the first sidecar write of a pass that downloads at least three files (raw-file and progress-file writes go through): exactly one WARNING about the sidecar for the whole pass, no further sidecar write attempted, every file `downloaded`, cycle `raw_complete`, raw files on disk, progress file deleted at rule 8 as today.
- [x] 2.7 Identity and manifest, with mirror-independent bytes and deep copies:
  (i) two runs of the same cycle on separate stores — the first mirror delivers everything; the first mirror answers 404 for some files and the second delivers them → the two `manifest.json` documents are equal, and neither contains the string `delivery` or a key naming a delivering mirror;
  (ii) one store: mirror A completes the cycle (`RealUpsertRepository`), `source_object_identity` is deep-copied, one file is deleted from the store (a file changed in place would be judged already done on a `raw_complete` cycle, #3551), mirror B delivers it again with the same bytes, `build_manifest` and `download_plan` again → the identity equals the copy, while the sidecar now says B for that file.
  The pinned `SOURCE_POLICY_DIGEST` / `MANIFEST_DIGEST` test of `tests/test_ifs_adapter_http_status.py` passes unedited.
- [x] 2.8 Labels only, on the real path with two local `Mirror` servers routed as the read-timeout tests do: each record's `source` is exactly one of the configured labels, the sidecar's bytes contain neither `127.0.0.1` nor a port of the mirrors nor `?`, and `delivered_by` computed from the same pass has exactly those labels as keys.
- [x] 2.9 CLI (`cli._download_ifs` with `IFSAdapter.from_env` returning a scripted adapter that has two variables and `availability_checker = lambda _url: True`, since `_download_ifs` probes the cycle first): the success JSON's keys are exactly `{status, total_bytes_written, retry_count, files, delivered_by}`; with two mirrors delivering, `delivered_by` gives the number of distinct files per label (not the number of results — `files` stays the entry count); on an already complete cycle (`RealUpsertRepository`) it is `{}`; the unavailable-path JSON is unchanged (the existing equality test in `tests/test_ifs_adapter.py` passes unedited).
- [x] 2.10 Not tied to the progress file: (a) the progress-file write fails on its first write (`patch_progress_write`) → the sidecar still records every file of the pass; (b) a `raw_complete` cycle (`RealUpsertRepository`) with one file deleted from the store (or truncated to 0 bytes) → that file is fetched again and its record replaced, although no progress file is in use.

Must-preserve controls (green before and after):

- [x] 2.11 `tests/test_ifs_adapter.py`, `tests/test_ifs_adapter_http_status.py`, `tests/test_ifs_adapter_mirror_order.py`, `tests/test_ifs_adapter_read_timeout.py`, `tests/test_ifs_adapter_resume.py`, `tests/test_e2e_ifs.py`, `tests/test_download_bbox_clip.py`, and the GFS / ERA5 adapter test files pass without a change to their assertions. If one fails, stop and report it instead of editing it.
- [x] 2.12 Early returns: a pass over a complete cycle (`RealUpsertRepository`, nothing to download) neither creates nor rewrites the sidecar (absent stays absent; present keeps its bytes) and does not read it.
- [x] 2.13 Mutations, each shown red and reverted (sha checked): record the first configured mirror instead of the delivering one (2.1); write the sidecar from this pass's results only (2.3); delete the sidecar at rule 8 (2.2); overwrite after a failed read (2.5); let a write failure propagate (2.6); warn on every file after a write failure (2.6); write the label into the manifest's `metadata` (2.7 (i)); record `source_url` instead of the label (2.1 and 2.8, by exact equality); count results instead of distinct files in `delivered_by` (2.9); count already-done files in `delivered_by` (2.9); do the sidecar write only when `progress_header` is not None (2.10 (a) and (b)); write the sidecar on the early-return path (2.12); write once per manifest entry instead of once per fetch (2.2).

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate (`scripts/governance/audit_repo_entropy.py --mode hard-gate`) failing 0; `openspec validate record-ifs-delivering-mirror --strict --no-interactive` before archive and `openspec validate --specs --strict --no-interactive` after it.
- [x] 3.2 Local: the files of 2.11 plus the new file, `tests/test_node27_download_cycles.py`, `tests/test_node27_raw_retention.py`, `tests/test_orchestration_chain.py`, the scanner guards (`tests/test_status_literal_scan.py`, `tests/test_status_vocab_parity.py`, `tests/test_import_layering_guard.py`, `tests/test_role_boundary_static.py`, `tests/test_any_ratchet.py`, `tests/test_facade_name_resolution.py`, `tests/test_resolve_surface_guard.py`, `tests/test_path_canonicalization_family_guard.py`, `tests/test_retry_accounting_ast_guard.py`, `tests/test_time_helper_consolidation.py`, `tests/test_source_scoped_dispatch.py`, `tests/test_ci_shard_tests.py`, all `tests/test_entropy_audit_*.py`), green; mutations shown red.
- [ ] 3.3 node-27: the same IFS test files in a temporary worktree, green, plus the grib-marked IFS e2e; receipt on the PR.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [ ] 3.5 Deployment to node-27 needs the owner's go-ahead and is not part of this PR. After deployment, on the next cycle that completes: `manifest_digest` equal to the value before deployment, the sidecar present with plausible labels.

## 4. Docs (orchestrator)

- [x] 4.1 After archive: real text for anything the archive leaves as a placeholder; `openspec validate --specs --strict --no-interactive`.
- [x] 4.2 `docs/runbooks/production-ops/download-health-alert.md`: the two commands that list a raw cycle directory count one more file once the sidecar exists — make them count GRIB files, and name `delivery.json` where the directory's contents are described.
