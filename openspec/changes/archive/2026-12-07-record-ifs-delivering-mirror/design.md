# Design

All names are symbols in `workers/data_adapters/ifs_adapter.py` unless a path is given.

Change surface: `_download_entry` (success return), `download_plan` (the loop that appends per-file results), new module-level helpers next to the progress-file helpers, `workers/data_adapters/base.py::DownloadFileResult`, `workers/data_adapters/cli.py::_download_ifs`.

## Rules

1. **Result field.** `DownloadFileResult.source: str | None = None`, last field. `_download_entry` returns `source=<label>` on its `downloaded` result, where the label is the walk's `source` passed through `_safe_source_label`. Every other result (already done, failed, results built by the progress-file path) leaves it `None`.

2. **Sidecar.** `raw/IFS/<compact_cycle>/delivery.json`, next to `manifest.json`; name in a constant `IFS_DELIVERY_FILENAME`, schema id `nhms.ifs.delivery.v1`:

   ```json
   {"schema": "nhms.ifs.delivery.v1", "source_id": "IFS", "cycle_time": "<ISO cycle time>",
    "files": {"<local_key>": {"source": "<label>", "checksum": "<sha256>", "size_bytes": 123}}}
   ```

   `cycle_time` is `manifest.cycle_time.isoformat()` (as the progress header writes it); `size_bytes` is the result's `bytes_written` (the stored size, after clipping); `checksum` the result's `checksum`. Written with `object_store.write_bytes_atomic`, `json.dumps(..., indent=2, sort_keys=True)`, as the progress file is; the key is `raw/{source_id}/{format_cycle_time(cycle_time)}/{IFS_DELIVERY_FILENAME}`. No `source_policy_digest` in it: a record states a fact about a file on disk, whatever the policy was.

3. **When it is written.** In `download_plan`'s download loop, immediately after `_download_entry` returned for a file (the place where `completed_by_key` is set), when that result is `downloaded` and carries a `source`: the record replaces any earlier record for that `local_key` in the in-memory map and the whole document is written. This does **not** depend on `progress_header`: a `raw_complete` cycle that fetches a file again because it is missing or empty has no progress file and is still recorded (a file damaged in place is not fetched again on a `raw_complete` cycle today — the trust check compares against the manifest the same command has just rewritten, #3551 — so nothing is recorded for it), and so is a pass whose progress recording has stopped. A manifest has one entry per variable and several entries share one `local_key`; the loop fetches each `local_key` once and re-appends that result for the other entries — only the fetch writes. One write per fetched file, so a pass that is killed keeps the records of the files it finished. The early returns of `download_plan` (nothing to download) neither read nor write the sidecar.

4. **Merge, not rewrite.** The existing sidecar is read once per pass, lazily, immediately before the first write of that pass, with `object_store.exists(key)` and then `object_store.read_bytes_limited(key, max_bytes=…)` (as `_read_download_progress` does):
   - `exists` is false → start from an empty map;
   - read and valid for this cycle (a JSON object with the schema id, `source_id` "IFS", this `cycle_time`, and `files` an object) → start from its `files`; a record that is not `{source: non-empty str, checksum: str, size_bytes: int}` (a bool is not an int) is dropped, the rest kept;
   - read but not valid for this cycle (`ValueError` — which covers JSON and UTF-8 decoding errors — or `RecursionError` while parsing, or any of the conditions above not met) → one WARNING, start from an empty map (the file is replaced by the first write);
   - `exists` or the read raises `OSError` or `ObjectStoreError` (the read-limit error included) → one WARNING and no recording in this pass: a file that could not be read is never overwritten.
   Records of files this pass did not fetch are carried over untouched, whether or not the manifest still lists them.

5. **Failure isolation.** A failed sidecar write (`OSError`, `ObjectStoreError`, `ValueError` out of the write) is one WARNING (`exc_info=True`, same shape as the progress file's) and ends the recording for this pass; later files of the pass are downloaded and not recorded, and nothing more is logged about the sidecar. So a pass logs at most one WARNING about reading the sidecar and at most one about writing it. The sidecar helpers do not raise: no sidecar failure changes a file's result, the cycle's status, the progress file, or deletes anything. The sidecar is never deleted by the adapter (rule 8 of #3533 deletes the progress file only).

6. **Staleness.** A record carries the checksum of the bytes that mirror delivered. A reader that wants to rely on a record compares it with the file on disk (the manifest's observed checksum); a record whose checksum differs is stale and means nothing. The adapter itself never reads records for a decision. This is stated in the spec so that a later consumer does not trust a stale record.

7. **CLI.** `_download_ifs` adds `"delivered_by"` to the success JSON: a dict label → number of **distinct `local_key`s** among `result.files` with `status == "downloaded"` and that `source` (results repeat per manifest entry, eight per file in production; counting results would multiply the number). Built from the pass's results, not from the sidecar. A file carried over by the progress file or already in place is `already_done` and is not counted; nothing fetched → `{}`. Only the success JSON gains the key: the failed-download path prints no JSON today and still prints none, and the unavailable-path JSON is unchanged.

8. **Labels only.** What is written to the sidecar and to stdout is the configured mirror name. A resolved URL, a query string or a token never is: at the point where the record is made the adapter holds the label and the `ecmwf-opendata://<label>/…` template only, never the URL the client library resolved.

Must preserve: see proposal.md. Governing invariant: **nothing derived from which mirror delivered a file reaches `manifest.json` or any identity digest.**

Sibling surfaces: `build_manifest` / `_refresh_manifest_source_object_identity` (must not read the sidecar); the progress-file helpers (same directory, different lifetime); `verify_manifest`; `scripts/node27_raw_retention.py::_dir_size` (counts the file's bytes, nothing else); GFS / ERA5 constructors of `DownloadFileResult`; the runner's parsing of the CLI's last stdout line (takes the dict, reads no key).

Seams under test: `download_plan` on an adapter with scripted mirrors (as `tests/test_ifs_adapter_mirror_order.py` does) and the object store on `tmp_path`; `cli._download_ifs` for the JSON. A test that needs a second pass to find files already done uses `RealUpsertRepository` of `tests/test_ifs_adapter_resume.py` (the plain fake resets `raw_complete` to `discovered` on upsert, so its second pass fetches everything again).

A fact the tests must respect: `source_object_identity` embeds, per file, the observed checksum of the bytes on disk, and `_refresh_manifest_source_object_identity` writes it into `manifest.json`. The identity therefore depends on the bytes, never on the mirror — and a test that lets different mirrors return different bytes will see different manifests for a reason that has nothing to do with this change. `download_plan` also mutates `manifest.metadata` in place: comparisons need deep copies.

Non-goals: a consumer of the sidecar; back-fill; GFS; an INFO log line.

## Review focus

- Any path on which the sidecar's content, existence or failure changes a download result, the cycle status, the manifest, or an identity digest.
- Loss of earlier records: a second pass that downloads one file must leave the other files' records as they were.
- Anything other than a configured label reaching the sidecar or stdout (SAS token, resolved host).
- The read-failure rule: never overwrite a sidecar that could not be read.
- `DownloadFileResult` consumers outside the IFS adapter.
