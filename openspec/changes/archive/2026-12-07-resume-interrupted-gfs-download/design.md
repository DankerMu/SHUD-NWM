# Design

The model is `openspec/changes/archive/2026-12-06-resume-interrupted-ifs-download/design.md` (#3533). Its rules 1–8 and its "Why these are safe" apply to GFS with the source replaced; they are restated here so that this file can be reviewed on its own, and the GFS differences are marked.

## The progress file

Key: `raw/<source_id>/<YYYYMMDDHH>/download-progress.json` (GFS: `raw/gfs/…`), next to `manifest.json`, written with `write_bytes_atomic`.

```json
{
  "schema": "nhms.gfs.download_progress.v1",
  "source_id": "gfs",
  "cycle_time": "<the manifest's cycle time, isoformat>",
  "source_policy_digest": "<_stable_digest of the manifest's source_policy>",
  "files": {
    "<local_key>": {
      "size_bytes": 123456,
      "checksum": "<sha256 of the stored bytes>",
      "entry_metadata": {"idx_selectors": {"<variable>": {"…": "…"}}}
    }
  }
}
```

`entry_metadata` is GFS only and optional (rule 9). The IFS document is unchanged: schema `nhms.ifs.download_progress.v1`, records with `size_bytes` and `checksum` only.

A record is evidence written by the write path: it exists only because this adapter stored those bytes under that key in a pass with that policy. The manifest's `source_object_identity` is a snapshot of whatever is on disk when the manifest is built; trusting it for an unfinished cycle would let a file vouch for itself (`test_raw_complete_untrusted_existing_object_is_redownloaded_not_already_done`).

## Rules (GFS `download_plan`)

"A pass" is one call of `download_plan`. The pass's record map and its "stopped recording" state are local to the call.

1. **When the progress file is used at all.** Only when the manifest carries a `source_policy` mapping and the cycle row, as `download_plan` reads it at the start of the pass, is absent or `discovered`, `downloading` or `failed_download` (`CYCLE_DOWNLOAD_UNFINISHED_STATUSES`). Decided once per pass. For every other status the pass neither reads nor writes nor deletes the progress file. (`build_manifest`'s upsert turns `downloading`, `failed_download` and the later failure statuses into `discovered` and keeps `raw_complete` and later; so rule 1 cannot tell an unfinished download from one run again after a later stage failed — rule 8 keeps them apart.)
2. **Read.** `read_bytes_limited`, limit 256 KiB. Usable only if it is a JSON object with this schema id, source, cycle and the policy digest of the current manifest, and a `files` mapping in which every record has an integer `size_bytes` and a string `checksum` (GFS: and, when present, an `entry_metadata` object whose only keys are `idx_selectors` and / or `idx_selector`, each a JSON object — any other key or shape is a malformed record). One malformed record makes the whole file unusable. `OSError`, `ObjectStoreError`, `ValueError`, `RecursionError` while loading → unusable. Unusable counts as absent: a warning, no error, nothing trusted.
3. **Trust.** An entry is done when its key has a record and the stored file's size and sha256 equal the record; the size guards the `raw_complete` path uses (`expected_size_bytes or min_file_size_bytes`, `max_file_size_bytes`) apply first. The manifest-identity path (`_already_done_result`) runs first, as today, including its `FileTooLargeError` for an oversized stored file (the pass fails, as today); the record path is asked only when that path returned nothing. A file the record path cannot confirm for any reason — oversized, unreadable, mismatch — is fetched again.
4. **Map.** The pass's map starts with exactly the records rule 3 has just verified. A file that is `already_done` through the manifest identity is never turned into a record.
5. **Write.** In `download_plan`, after `_download_entry` returned a `downloaded` result for a key and before the per-file `_persist_manifest_metadata`: add the record (size and sha256 from the result — the bytes just stored — and rule 9's metadata) and rewrite the progress file. Not inside `_download_entry` (an error there deletes the raw file just stored). The file is not rewritten before the first new file of the pass is stored.
6. **Order.** Bytes first, record second. A crash between the two → that file is fetched again.
7. **Write failure.** Caught (`OSError`, `ObjectStoreError`, `ValueError`), one warning per pass, the pass stops recording; the download goes on, results unchanged, no raw file deleted.
8. **End of use.** A pass in which rule 1 held deletes the progress file when every file is in place, before `verify_manifest` — after its downloads, and in the nothing-to-download branch for a row that is not `raw_complete` (also when rule 7 stopped the recording). A delete error is logged and does not fail the pass. So a cycle that once had all its files has no progress file: a download run again after a later-stage failure fetches everything, as today, and a file that was stored intact but fails verification is not trusted a second time.
9. **GFS: selector metadata travels with the record.** `_download_cloud_mirror` writes `idx_selectors` (and, for a one-variable bundle, `idx_selector`) into the fetched entry's `metadata`; the per-file manifest write carries them into `manifest.json`. A file taken from a record is not fetched, so the pass would end with a manifest that lacks them for that bundle. Therefore:
   - the record written by rule 5 carries, as `entry_metadata`, those of the two keys `idx_selectors` / `idx_selector` that the entry handed to `_download_entry` has after the fetch (none for a NOMADS fetch → no `entry_metadata` key);
   - when rule 3 trusts a record that has `entry_metadata`, those two keys — nothing else — are put into the `metadata` of the entry the first loop is looking at (the first entry of that `local_key` — the same one `_download_entry` would have been given), and the record stays in the map unchanged;
   - a pass that restored metadata from at least one record calls `_persist_manifest_metadata` once right before it deletes the progress file (rule 8) — in both places rule 8 deletes: the nothing-to-download branch of a row that is not `raw_complete` (after the `raw_complete` early return), and after the fetch loop. Entry metadata is not part of `source_object_identity`, and since #3551 the final refresh writes only when the identity differs; without this write the stored manifest could stay the one `build_manifest` wrote, without selectors, while the record that carried them is deleted. The fetch branch needs it too: its per-file `_persist_manifest_metadata` runs only after a file was stored, and the fetch loop can store nothing — a record check that fails for the first entry of a key (a transient read error) and succeeds for a later entry of the same key sets `needs_download` although every key ends up done (review round 1, seat A, reproduced). When files were stored the extra write repeats the last per-file write. An error of this write propagates out of `download_plan`, as an error of the refresh does today; the progress file is still there, so the next pass resumes and restores again.
   Result: at `raw_complete`, the stored manifest of a cycle completed over several passes has the same selector metadata for every bundle as one completed in a single pass.

Several manifest entries share one `local_key` (all variables of a forecast hour); `download_plan` handles each key once (`already_done_by_key`, `completed_by_key`). Records and every count in the tests are per distinct `local_key`.

## The shared module

`workers/data_adapters/download_progress.py` (next to `cycle_hours.py`, the existing module both adapters import; it needs `DownloadManifest`, `ManifestEntry`, `DownloadFileResult` from `base.py`, so it cannot live in `packages/common`).

- Moved from `ifs_adapter.py`: `_download_progress_header`, `_read_download_progress`, `_usable_download_progress_records`, `_download_progress_already_done_result`, `_write_download_progress`, `_delete_download_progress`, and the constants for the file name, the read limit and the statuses. Public names in the new module (no leading underscore); the implementer picks them.
- Parameters the callers supply: the schema id; the source label that appears in the log text (`"IFS"` / `"GFS"`); the caller's logger (IFS tests filter log records by the logger name `workers.data_adapters.ifs_adapter` and count exactly one warning); the caller's digest function (`_stable_digest` stays defined in each adapter — tests call `ifs_module._stable_digest` and `gfs_module._stable_digest` — and the shared module does not get a third copy); and, for the record reader / writer, whether records may carry `entry_metadata` (GFS yes, IFS no — for IFS an unknown record key is dropped on read exactly as today).
- How these are passed (keyword arguments, or one small frozen dataclass per adapter built at module level) is the implementer's choice; the constraint is the result: for IFS, the same log records (logger name, level, formatted text), the same file bytes, the same return values on every path.
- `IFS_DOWNLOAD_PROGRESS_SCHEMA` stays a module constant of `ifs_adapter.py` with its text unchanged. `IFS_DOWNLOAD_PROGRESS_FILENAME`, `IFS_DOWNLOAD_PROGRESS_READ_LIMIT_BYTES` and `IFS_DOWNLOAD_PROGRESS_STATUSES` are removed (nothing else referenced them); both adapters build the key with `download_progress.FILENAME`.
- The import of the new module shifts the lines below the import block in both adapters; `docs/forcing数据处理流程与rSHUD一致性说明.md` cites `ifs_adapter.py:51` and `gfs_adapter.py:47` for the variable tables (the GFS citation is already three lines off at HEAD: `GFS_VARIABLES` is at `:50`). The orchestrator updates the four citations; the implementer reports the new line of `IFS_VARIABLES` and of `GFS_VARIABLES`.

## Why these are safe (GFS)

- Truncated file: excluded by the atomic write; a record that does not match size and sha256 is not trusted anyway.
- Foreign or stale bytes on a key: no record, or no match → fetched again.
- Policy change: the digest covers the whole `source_policy` (variables, bbox, hours, segments, `source_backends`, `mirror_base_urls`, selector schema / policy, `max_retries`, `max_wait_seconds`, the two cooldown settings) → the whole file is unusable. Changing a retry or cooldown setting therefore also gives up the resume of cycles in flight — the safe direction. `source_policy` holds no timestamp, cooldown state or chosen backend, so two honest passes of one cycle have the same digest.
- Bytes differ by backend (NOMADS filter output vs mirror ranges clipped by cdo), and cdo output need not be reproducible: irrelevant — a record is bound to the sha256 of the bytes that were stored, whichever backend delivered them.
- Another cycle's or source's progress file (an IFS one included: different schema id and source) → unusable.
- `raw_complete` reopened because a file is missing: progress file not used (rule 1); manifest-identity trust never recorded (rule 4).
- `canonical_ready` and later: not touched.
- Later-stage failure and download run again: row is `discovered`, rule 1 holds, rule 8 removed the file → everything fetched, as today.
- Stored intact but fails verification: rule 8 deleted the file before verification.
- Restored selector metadata (rule 9) comes from a record that rule 3 has just bound to the stored bytes by sha256, written by the pass that selected those byte ranges under the same policy (the selector schema version and APCP selector policy are part of `source_policy`). `_download_cloud_mirror` sets the selectors only after every range was fetched, and a later clip or size failure fails the fetch, so a `downloaded` result never carries selectors of bytes that were not stored. Only the two selector keys can be restored (rule 2), so a record cannot overwrite `bundle`, `variables` or any other entry field. Entry metadata is not hashed into `source_object_identity` / `manifest_digest`.
- Rule 9 changes no converter output today: the converter reads `idx_selector` from the APCP entry, which exists only for one-variable bundles; production bundles carry `idx_selectors` on the bundle's first entry, which nothing reads yet (#3567). What rule 9 buys is that the progress record is the only place this information survives a resumed pass (`build_manifest` rewrites the manifest of an unfinished cycle on every pass), so a resumed cycle's manifest does not differ from a single-pass one.
- Two writers: each rewrites the whole file from its own map; one may drop the other's records → those files are fetched again. A record never describes bytes its writer did not store.
- Readers of the raw directory: readiness (`services/orchestrator/source_cycle_raw_manifest.py`), the runner's completeness check, the canonical converter, `verify_manifest` and the NFS-to-object-store staging go by the manifest's keys; raw retention sizes with a recursive listing and removes the whole directory. The implementer re-checks each (file:line) and lists them in the report; `stage_nfs_raw_manifest_to_object_store` and retention's delete path were not read to the end during recon.

## Cost

One small JSON rewrite per stored file (57 per cycle with the default hours; with selectors a record is on the order of 1–2 kB, the file stays far below the 256 KiB read limit — the fixture review's estimate for 57 files with the longest selector warnings is about 65 kB; the implementer measures and reports it; if it can exceed half the limit, stop and report), and on a resumed pass one sha256 per recorded file.

## Review focus

- Any path on which a record is written before the bytes are durably under the final key, or for bytes this pass did not store.
- Any path on which a file is trusted without size and sha256 matching, or with a progress file of another policy / cycle / source, or for a row status outside rule 1.
- `raw_complete` and later: byte for byte, with a repository whose upsert behaves like the real one.
- A progress-file read problem ends in "absent", never in an exception; a write problem never deletes a raw file or fails an entry.
- IFS after the move: identical log records, file bytes and results; a progress file written by the code before the move is honoured by the code after it.
- Rule 9: the manifest at `raw_complete` after resume equals, in entry metadata, the manifest of a single-pass completion — in the fetch-some branch and in the nothing-to-download branch.
