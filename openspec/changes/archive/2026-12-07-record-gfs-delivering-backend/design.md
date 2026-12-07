# Design

GFS names are symbols of `workers/data_adapters/gfs_adapter.py`, IFS names of `workers/data_adapters/ifs_adapter.py`, unless a path is given. The model is `openspec/changes/archive/2026-12-07-record-ifs-delivering-mirror/design.md` (rules 1–8 there); this change applies the same rules to GFS and moves the helpers to a shared module.

## The shared module

`workers/data_adapters/delivery_record.py`, modelled on `download_progress.py`:

- `FILENAME = "delivery.json"`, `READ_LIMIT_BYTES = 256 * 1024`.
- `@dataclass(frozen=True) class DeliveryFormat`: `schema: str`, `label: str` (the word used in log messages: "IFS", "GFS"), `logger: logging.Logger` (the adapter's own logger, so records keep their logger name).
- `delivery_header(manifest, delivery_format)`, `read_delivery_records(object_store, key, manifest, delivery_format)`, `valid_delivery_records(payload, header)`, `write_delivery_records(object_store, key, manifest, records, delivery_format)` — the bodies of today's IFS helpers with the schema id, the word "IFS" in the four log messages and the logger taken from `delivery_format`. Same exceptions caught, same return values, same `json.dumps(..., indent=2, sort_keys=True)`, same `read_bytes_limited` bound.
- The module imports from neither adapter.

IFS side: `IFS_DELIVERY_SCHEMA` stays in `ifs_adapter.py` with its text; `IFS_DELIVERY_FORMAT = DeliveryFormat(schema=IFS_DELIVERY_SCHEMA, label="IFS", logger=LOGGER)`. `_read_delivery_records(object_store, key, manifest)` and `_write_delivery_records(object_store, key, manifest, records)` stay as module-level names with their signatures, each one line that calls the shared function with `IFS_DELIVERY_FORMAT` — `download_plan` calls them as today (its diff is empty) and `tests/test_ifs_adapter_delivery_record.py` calls `_write_delivery_records` directly. `IFS_DELIVERY_FILENAME` stays (its value is the shared `FILENAME`); `_delivery_header`, `_valid_delivery_records` and `IFS_DELIVERY_READ_LIMIT_BYTES` go unless a test or another module references them (grep; keep what is referenced, say which).

## GFS rules

1. **Result field.** `_fetch_entry_payload` returns `(payload, retries, backend)`, `backend` being the loop variable at its one success return. `_download_entry` sets `source=backend` on its `downloaded` result and still returns `(result, retries)`. Every other result — failed, already done through the stored manifest identity, already done through a progress record — leaves `source` `None`.

2. **Sidecar.** Key `raw/{self.config.source_id}/{format_cycle_time(cycle_time)}/{delivery_record.FILENAME}`, next to `manifest.json` (the directory `build_manifest` and the progress file use). Document:

   ```json
   {"schema": "nhms.gfs.delivery.v1", "source_id": "gfs", "cycle_time": "<manifest.cycle_time.isoformat()>",
    "files": {"<local_key>": {"source": "<backend>", "checksum": "<result.checksum>", "size_bytes": <result.bytes_written>}}}
   ```

   `GFS_DELIVERY_SCHEMA = "nhms.gfs.delivery.v1"`, `GFS_DELIVERY_FORMAT = DeliveryFormat(schema=GFS_DELIVERY_SCHEMA, label="GFS", logger=LOGGER)`. `source_id` is `manifest.source_id` (whatever case the GFS manifest uses — read it, do not assume). No `source_policy_digest`, no `idx_selectors`: a record states which backend delivered the bytes on disk, nothing else.

3. **When it is written.** In `download_plan`'s download loop, after `_download_entry` returned for a file and after the progress-file write, before `results.append(result)` and `_persist_manifest_metadata(manifest)`: when the result is `downloaded` and has a `source`, the record replaces any earlier record of that `local_key` in the in-memory map and the whole document is written. Not tied to `progress_header`: a `raw_complete` cycle that fetches a missing or changed file again (no progress file in use) is recorded, and so is a pass whose progress recording has stopped. A bundle has several manifest entries per `local_key`; the loop fetches a key once and re-appends the same result for the other entries — one record and one write per fetched file, not per entry. Not inside `_download_entry`'s `try` (a failure there deletes the stored file).

4. **Merge, not rewrite.** The existing sidecar is read once per pass, lazily, immediately before the first write of that pass, by `read_delivery_records` (missing → empty map; valid for this cycle → its records, malformed ones dropped; not valid for this cycle → one WARNING, empty map; store error on `exists` or on the read → one WARNING and no recording in this pass, the file is never overwritten). Records of files this pass did not fetch are carried over untouched: files already in place, files a progress record vouched for, files the manifest no longer lists.

5. **Failure isolation.** A failed write is one WARNING and ends the recording for the pass; the helpers do not raise. At most one WARNING about reading and one about writing per pass. No sidecar failure changes a file's result, the cycle status, the retry count, the progress file or the manifest, or deletes anything. The adapter never deletes the sidecar (the progress file's deletion at completion does not touch it).

6. **Early returns.** Every return of `download_plan` that comes before the download loop — the pre-scan failure (`FileTooLargeError`), the `raw_complete` row, and the two nothing-to-download returns — neither reads nor writes the sidecar: the read is lazy and sits in the loop, so this holds by construction and must stay so.

7. **Staleness.** A record's checksum is that of the bytes the backend delivered. A reader that relies on a record compares it with the file on disk; a record whose checksum differs is stale and means nothing. The adapter itself never reads a record for a decision.

8. **CLI.** `cli._download` adds `"delivered_by"`: backend → number of distinct `local_key`s among `result.files` with `status == "downloaded"` and that `source`, keys sorted; `{}` when nothing was fetched. Built from the pass's results, not from the sidecar. The other four keys, the failed-download path and `_download_era5` are unchanged. An adapter whose results carry no `source` attribute at all must not appear in the repo's tests as a non-empty list (`tests/test_slurm_array_contract.py`'s fake returns `files=[]`); read `source` the way `_download_ifs` does.

9. **Labels only.** The label is the configured backend name (`s3`, `gcs`, `azure`, `ftpprd`, `nomads`). `mirror_base_url(backend)`, a resolved URL, a query string never reach the sidecar or stdout.

Governing invariant: **nothing derived from which backend delivered a file reaches `manifest.json`, `source_policy_identity()` or `source_object_identity`.**

## Facts the tests must respect

- `source_object_identity` embeds the observed checksum of the bytes on disk. NOMADS and a cloud mirror deliver different bytes for the same file in production, so "identity unchanged when another backend delivers" is NOT a property of the system and is not asserted for different bytes. What is asserted: with the same bytes on disk, the manifest, the identity and the trust decision depend neither on whether `delivery.json` exists or what it holds, nor on which backend delivered those bytes (two cloud mirrors under a patched cdo store identical bytes — the same-bytes case the IFS spec asserts).
- A second pass finds files already done only with a repository whose upsert preserves statuses (`RealUpsertRepository` of `tests/test_gfs_adapter_manifest_persistence.py`).
- `download_plan` mutates `manifest.metadata` in place: comparisons need deep copies.
- A cloud mirror makes one attempt per file: the chain moves on to the next backend on `IdxRecordNotFoundError`, `NetworkDownloadError`, `RateLimitedError` (cooldown opened) or an active cooldown; an `OSError` out of an injected downloader is not wrapped on the cloud path and ends the file. NOMADS retries, and its 404 is `FileUnavailableError` (the chain moves on).
- The cloud path needs cdo patched (`_patch_cdo` of `tests/test_gfs_adapter.py`) and an `.idx` fixture; the downloader fakes of `tests/test_gfs_adapter.py` / `tests/test_gfs_adapter_resume.py` show how a backend is made to fail in each way.

## Sibling surfaces

`build_manifest`, `_refresh_manifest_source_object_identity`, `_trusted_prior_source_object_identity`, `verify_manifest` (must not read the sidecar); the progress-file code (same directory, different lifetime); `_progress_record` (must not gain the source); readers of the raw cycle directory — `scripts/node27_raw_retention.py` (`_dir_size`, whole-cycle delete), `services/orchestrator/source_cycle_raw_manifest.py`, `scripts/node27_download_cycles.py`, `scripts/node27_download_health_alert.py`, the canonical converter's GFS input listing: each goes by manifest keys or sizes, to be re-verified and reported with file:line; IFS has had the same file in its raw directories in production since 2026-12-07.

## Review focus

- Any path on which the sidecar's content, existence or failure changes a download result, the cycle status, the manifest or an identity digest.
- The extraction: any difference in the IFS file's bytes, in a log record (logger name, level, text), or in what the IFS `download_plan` does.
- Loss of earlier records on a second pass; overwrite after a failed read.
- The label when a backend other than the first delivers, for each way the earlier ones fail.
- `delivered_by` counting entries instead of files.
