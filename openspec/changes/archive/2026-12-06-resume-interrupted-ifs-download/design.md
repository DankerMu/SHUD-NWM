# Design

## The progress file

Key: `raw/IFS/<YYYYMMDDHH>/download-progress.json`, next to `manifest.json`, written with `write_bytes_atomic`.

```json
{
  "schema": "nhms.ifs.download_progress.v1",
  "source_id": "IFS",
  "cycle_time": "<the manifest's cycle time, same text as in the manifest>",
  "source_policy_digest": "<_stable_digest of the manifest's source_policy>",
  "files": {
    "<local_key>": {"size_bytes": 778772, "checksum": "<sha256 of the stored bytes>"}
  }
}
```

It is evidence written by the write path, not an observation of the disk: a record exists only because this adapter stored those bytes under that key in a pass with that policy. That is the difference from the manifest's `source_object_identity`, which is a snapshot of whatever is on disk when the manifest is built — trusting that snapshot for an unfinished cycle would let a file vouch for itself, which is what `test_raw_complete_untrusted_existing_object_is_redownloaded_not_already_done` forbids.

## Rules

"A pass" below is one call of `download_plan`. The pass's record map and its "write failed, already warned" flag are local to that call — nothing is kept on the adapter object.

1. **When the progress file is used at all.** Only when the manifest carries a `source_policy` mapping, and the cycle row as `download_plan` reads it at the start of the pass is absent or has one of the statuses `discovered`, `downloading`, `failed_download`. The decision is made once per pass; the status changes the pass itself makes (`downloading`, `raw_complete`) do not alter it. For every other status the pass neither reads nor writes the progress file and behaves exactly as today. Which statuses reach `download_plan` unchanged is decided by `upsert_forecast_cycle` (`packages/common/met_store.py`), which `build_manifest` calls first: it keeps `raw_complete` … `complete`, `published` and `cancelled`, and turns every other status — `failed_convert` and the later failures included — into `discovered`. So rule 1 cannot tell an unfinished download from a download run again after a later stage failed; rule 8 is what keeps the two apart.
2. **Read.** Load the progress file with `read_bytes_limited` (limit 256 KiB; 53 records are about 11 kB). It is usable only if it parses as a JSON object with this schema id, this source, this cycle, the policy digest of the current manifest, and a `files` mapping in which every record has an integer `size_bytes` and a string `checksum`. One malformed record makes the whole file unusable. Any `OSError`, `ObjectStoreError`, `ValueError` (which covers JSON and Unicode errors) or `RecursionError` (deeply nested input) while loading means unusable. Unusable counts as absent — no error, nothing trusted.
3. **Trust.** With a usable progress file, an entry is done when its key has a record and the stored file's size and sha256 equal the record. The existing size guards (`min_file_size_bytes`, `max_file_size_bytes`) apply first, as today. The result is the same `already_done` result the `raw_complete` path gives.
4. **Map.** The pass's map starts with the records that rule 3 has just verified against the disk — only those. Without a usable progress file it starts empty. A file that is `already_done` for any other reason (the manifest-identity path) is never turned into a record: that path rests on an observation of the disk, and writing it down would launder an observation into write evidence.
5. **Write.** In `download_plan`, after `_download_entry` has returned a `downloaded` result for a key: add the record (size and sha256 of the bytes just stored) to the map and rewrite the progress file with `write_bytes_atomic`. Not inside `_download_entry`: there the write would sit inside the per-mirror `try`, and an error would delete the raw file just stored and fail the entry. The progress file is not rewritten before the first new file of the pass is stored, so a resumed pass that is interrupted before it stores anything leaves the previous progress file intact.
6. **Order.** Bytes first, record second. A crash between the two leaves a stored file without a record; it is fetched again.
7. **Write failure.** The write in rule 5 has its own `try`; `OSError`, `ObjectStoreError` and `ValueError` are caught, a warning is logged once per pass, and the pass stops recording. The download goes on and the results are unchanged. The only consequence is that an interruption of this pass costs the re-fetch it costs today.
8. **End of use.** When a pass in which rule 1 held has every file in place and goes on to `verify_manifest` — after its downloads, or at once when nothing was missing — it first deletes the progress file (also when rule 7 stopped the recording). From there on everything is as before this change: verification passes → `raw_complete`; verification fails → `failed_download`, and the next pass fetches every file again. A delete error (`OSError`, `ObjectStoreError`, `ValueError`) is logged and does not fail the pass. Consequences: a cycle that once had all its files has no progress file, so a download run again after `failed_convert` or a later failure (row turned into `discovered` by `build_manifest`) fetches everything, as it did before; and a file that was stored intact but does not pass verification cannot be trusted a second time. A pass killed between the delete and the status update costs one full re-fetch.

Several manifest entries share one `local_key` (all variables of a forecast hour are one bundle file), and `download_plan` fetches each key once. Records, and every count in the tests ("n files", "k stored"), are per distinct `local_key`.

## Why these are safe

- Truncated file: excluded by the atomic write, and a record that does not match the file's size and sha256 is not trusted anyway.
- Foreign or stale bytes on a key: no record, or a record that does not match → fetched again.
- Policy change (variables, bbox, hours, mirror set): the digest differs → the whole progress file is unusable. `source_policy` holds no timestamp, cooldown state or selected mirror, so two honest passes of one cycle have the same digest.
- Another cycle's or source's progress file copied into the directory: source / cycle mismatch → unusable.
- A `raw_complete` cycle opened again because a file is missing: the progress file is not used (rule 1), and files trusted through the manifest identity are never recorded (rule 4), so a later unfinished state cannot inherit trust from a disk observation.
- A cycle that is `canonical_ready` or later: not touched (rule 1); what a pass does for such a cycle is what it does today.
- A cycle whose later stage failed (`failed_convert` and after) and whose download is run again: the row is `discovered` by then, rule 1 holds, but rule 8 removed the progress file when the files were complete → everything is fetched, as today. Left over only if that delete failed (logged); then the files are still bytes this adapter stored under this policy with matching sha256.
- A file that is stored intact but fails verification: rule 8 deletes the progress file before verification, so the next pass does not trust it again.
- Residual, accepted: a progress file can outlive its use only if the row reaches a kept status (`raw_complete` or later) while the file still exists — a pass killed between its last record and the delete followed by a status set from outside, or a failed delete. A pass for such a row neither uses nor deletes it (rule 1); if the row later falls back to `discovered`, the files it vouches for are still bytes this adapter stored under this policy with matching sha256.
- Two writers (the runner holds one lock per source; `scripts/run_qhh_cycle.sh` calls the CLI directly): each rewrites the whole file from its own map, so one may drop the other's records → those files are fetched again. A record can never describe bytes its writer did not store.
- Consumers of the raw directory: readiness, the runner's completeness check, the canonical converter and `verify_manifest` read the manifest's keys; raw retention sizes with a recursive listing (the progress file adds a few kilobytes) and removes the whole directory.

## Cost

One small JSON rewrite per stored file (53 per cycle), and on a resumed pass one sha256 per already stored file — the same check the `raw_complete` path does.

## What a resumed pass does, step by step

`build_manifest` rewrites `manifest.json` and turns `downloading` / `failed_download` into `discovered`. `download_plan` reads `discovered`, gets no trusted identity from the manifest path, loads the progress file, marks the verified files `already_done`, sets `downloading` if anything is missing and fetches only that; if nothing is missing it takes the existing verify-only branch. With every file in place the progress file is deleted (rule 8); `verify_manifest` then checks every file as today and sets `raw_complete`.

## Review focus

- Any path on which a record is written before the bytes are durably under the final key, or for bytes this pass did not store (rule 4).
- Any path on which a file is trusted without both size and sha256 matching, or with a progress file of another policy / cycle / source, or for a cycle status outside rule 1.
- The `raw_complete` and `canonical_ready` behaviour byte for byte; a download run again after a later-stage failure, with the row going through `build_manifest` and an upsert that behaves like the real one.
- That a progress-file read problem of any kind ends in "absent", not in an exception out of `download_plan`; that a progress-file write problem never deletes a stored raw file or fails an entry.
