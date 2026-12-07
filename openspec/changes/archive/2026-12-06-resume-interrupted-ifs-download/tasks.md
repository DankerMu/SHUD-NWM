# Tasks

Risk packs:
- File IO / path safety / overwrite — selected: a new file under the raw cycle directory, and the decision to overwrite or keep a stored raw file (tests 2.1–2.6).
- Error handling / rollback / partial outputs — selected: interruption at every point, an unusable progress file, a progress-file write error (tests 2.2, 2.4, 2.5, 2.7, 2.8).
- Legacy compatibility / examples — selected: `raw_complete`, `canonical_ready` and the trusted-rule tests stay as they are (2.9).
- Concurrency / shared state / ordering — selected: write order "bytes, then record"; two writers lose records but never gain false ones (test 2.5; design.md).
- Schema / columns / units / field names — selected: the progress file's schema id and fields are pinned (test 2.1).
- Resource limits / large input — selected: the progress file is read with a size limit; one rewrite per stored file (test 2.7).
- Public API / CLI, Config, Auth / secrets, Release / packaging — not selected: no interface, key or dependency changes; the file holds keys, sizes and digests only.
- Documentation / migration notes — not selected: no runbook lists the files of a raw cycle directory (the implementer greps and reports if one does).

## 1. Implementation (implementer)

- [x] 1.1 `workers/data_adapters/ifs_adapter.py::download_plan`: write path per design.md rules 5–7 — after `_download_entry` returned a `downloaded` result, record it in the pass-local map and rewrite `raw/IFS/<cycle>/download-progress.json` atomically, in its own `try`; a write error is logged once per pass, recording stops, the download goes on. Nothing is written inside `_download_entry`.
- [x] 1.2 Read path per rules 1–4 — only with a `source_policy` in the manifest and a cycle row that is absent, `discovered`, `downloading` or `failed_download`; `read_bytes_limited` with 256 KiB; usable only for this schema / source / cycle / policy digest with well-formed records; trust only when size and sha256 of the stored file equal the record; the map starts with the verified records and never receives a file trusted through the manifest identity.
- [x] 1.5 Rule 8 — in both places where a pass in which rule 1 held goes on to `verify_manifest` (after the download loop; the verify-only branch), delete the progress file first, in its own `try`; the decision is the one made at the start of the pass, not the recording flag that rule 7 may have cleared.
- [x] 1.3 Every other status, `verify_manifest`, manifest building and the status flow are not changed. No GFS change. No state on the adapter object.
- [x] 1.4 Grep `docs/runbooks` and `scripts` for anything that lists or counts the files of a raw cycle directory (beyond what design.md names) and report it.

## 2. Tests (implementer)

A new file `tests/test_ifs_adapter_resume.py` with the helpers of `tests/test_ifs_adapter.py` (real `LocalObjectStore` in `tmp_path`, `FakeMetRepository`, a counting `downloader`). Manifests come from `build_manifest(...)` with several forecast hours, so that there are several distinct `local_key`s and a real `source_policy`; n and k count distinct `local_key`s, downloader calls are counted for the pass under test only.

Two ways a pass ends early, both used:
- **killed**: the downloader raises a custom `BaseException` subclass on its (k+1)-th call — it passes every `except Exception` on the way out, so the cycle row stays `downloading` and no further mirror is tried;
- **failed**: the downloader raises an ordinary exception for one key on every mirror — the pass ends with `failed_download`.

The next pass calls `build_manifest` again, as the CLI does (`FakeMetRepository.upsert_forecast_cycle` does not preserve `raw_complete`, so tests that need that status set it after `build_manifest`).

New behaviour — each shown red against the unmodified code first:

- [x] 2.1 After a killed pass and after a failed one, the progress file exists with the schema id, source, cycle, the policy digest of the manifest and one record per stored `local_key` whose size and sha256 equal the stored bytes. After a pass that reached `raw_complete` — in one go, or as a resumed pass, or through the verify-only branch — there is no progress file.
- [x] 2.2 Resume after "killed" and after "failed": the k stored keys give `already_done` results (k × variables-per-key results), the downloader is called exactly n − k times, `total_bytes_written` counts only the fetched files, `verify_manifest` passes, status `raw_complete`.
- [x] 2.4 Two interruptions: the third pass fetches only what neither earlier pass stored. And: a resumed pass killed before it stores anything leaves the progress file byte-identical.

Must-preserve controls — each shown to fail under the named mutation of the new code:

- [x] 2.3 A stored file without a record (planted bytes on a key of an unfinished cycle; usable progress file present for other keys) is fetched again and overwritten. Mutation: trust any existing file when a usable progress file exists.
- [x] 2.5 Record without matching bytes: the stored file replaced by other bytes of the same size, and by bytes of another size → fetched again. Crash between store and record: the pass is killed by a `BaseException` raised from the progress-file write of one key; the test first asserts the intermediate state — the raw file of that key exists and the progress file has no record for it — and then that the next pass fetches that key again. Mutations: compare size only → the same-size case fails; record before the bytes are stored → the intermediate-state assertion fails.
- [x] 2.6 Policy change (another `forecast_hours` set or bbox — whatever changes `source_policy`), another cycle's progress file copied in, another `source_id`, another schema id → nothing trusted, every key fetched. Mutation: skip the digest comparison.
- [x] 2.7 Unusable progress file: missing, empty, not JSON, a JSON list, `files` not a mapping, one record with a missing or wrongly typed field among good ones, deeply nested JSON (`"[" * 100000`), a file larger than the read limit → counts as absent, `download_plan` does not raise, every key fetched, and the pass writes a fresh valid progress file.
- [x] 2.10 Run again after a later-stage failure, with a repository whose upsert behaves like the real one for the statuses involved (keeps `raw_complete` … `complete`; turns `failed_convert` into `discovered`): a pass completes (`raw_complete`); the row is set to `failed_convert`; `build_manifest` and `download_plan` run again → every key is fetched again, zero `already_done`. Mutation: do not delete the progress file at completion → zero downloader calls, fails.
- [x] 2.11 Failed verification: every file stored and recorded (a killed pass that had stored all of them, or a pass whose verification fails by the means the existing verify tests use) and verification fails → `failed_download`, no progress file; the next pass fetches every key again. Mutation: delete only after a successful verification → the next pass fetches nothing, fails.
- [x] 2.12 Delete error at completion (`delete` raising `ObjectStoreError` for that key only): the pass still ends `raw_complete`, results unchanged, one warning. And: recording stopped by a write error (2.8) with a progress file of an earlier pass present → that file is still deleted at completion.
- [x] 2.8 Progress-file write error (`write_bytes_atomic` raising `OSError`, and separately `ObjectStoreError` — what the real `LocalObjectStore` raises — for that key only): the raw files stay, results are `downloaded`, the cycle reaches `raw_complete`, exactly one warning is logged. Mutations: let the error propagate; write the record inside `_download_entry` (the stored raw file is then deleted and the entry fails).
- [x] 2.9 Other statuses (the status is set after `build_manifest`, because the fake repository's upsert overwrites it; each leg also asserts that after the pass the progress file is absent, or byte-identical to what was there before — these passes neither write nor delete it):
  - the existing tests `test_raw_complete_untrusted_existing_object_is_redownloaded_not_already_done`, `test_raw_complete_trusted_existing_object_reuses_already_done` and the idempotent-retry test pass without edits;
  - `raw_complete` cycle; untrusted bytes planted on key A **after** `build_manifest` (so the manifest identity does not vouch for them), and a progress file that DOES record exactly those bytes → A is still fetched again. Mutation: use the progress file for a `raw_complete` cycle → fails;
  - no laundering: bytes on key A stored **before** `build_manifest`, cycle `raw_complete`, so the manifest identity trusts A; keys B and C missing; the pass fetches B and is killed while fetching C. After that pass there is no progress file. The next pass (row now `discovered` through `build_manifest`, A unchanged) fetches A again — nothing vouches for it. Mutation: let a pass that started as `raw_complete` write the progress file, seeded from every `already_done` result → A is then trusted and the test fails;
  - `canonical_ready` cycle with every file stored and a matching progress file: the downloader is called once per distinct `local_key` and every result is `downloaded` — what the unmodified code does (it has no trusted identity for that status). The discriminating assertions are the downloader call count and the per-file statuses, not the final status. Mutation: use the progress file for every status but `raw_complete` → zero downloader calls, fails.

## 3. Evidence floor

- [x] 3.1 `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.2 Local: `tests/test_ifs_adapter.py`, `tests/test_ifs_adapter_resume.py`, `tests/test_ifs_adapter_read_timeout.py`, `tests/test_e2e_ifs.py`, `tests/test_download_bbox_clip.py`, `tests/test_node27_download_cycles.py`, `tests/test_node27_raw_retention.py`, the readiness tests of `services/orchestrator/source_cycle_raw_manifest.py`, green; mutations shown red.
- [ ] 3.3 node-27: the same test files in a temporary worktree, green; receipt on the PR.
- [ ] 3.4 CI: every shard of Unit Tests (full) green.
- [ ] 3.5 Deployment to node-27 needs the owner's go-ahead and is not part of this PR; the live observation the issue describes (an interrupted pass followed by a pass that fetches only the rest) follows deployment.
