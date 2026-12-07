# Record which backend delivered each GFS raw file (#3561)

## Why

The GFS adapter walks `s3, gcs, azure, ftpprd, nomads` and takes the first backend that gives the file. Which one that was is thrown away: the result has no source, nothing is logged on success, and the manifest names the NOMADS URL for every file whatever delivered it. For GFS the backend is more than a hostname — cloud mirrors deliver `.idx`-selected byte ranges clipped locally, NOMADS delivers a server-side subset — so "who delivered this file" is the first question when two downloads of one cycle differ, and today it has no answer. IFS got its answer in #3553 (`raw/IFS/<cycle>/delivery.json`); #3553 named this as the follow-up.

## What changes

- `workers/data_adapters/gfs_adapter.py`
  - `_fetch_entry_payload` hands out the backend that delivered; `_download_entry` puts it on its `downloaded` result (`DownloadFileResult.source`, the field #3553 added).
  - `download_plan` records each downloaded file in `raw/gfs/<cycle>/delivery.json` (`{source, checksum, size_bytes}` per `local_key`), merged across passes, kept after the cycle completes. Same shape and rules as the IFS file; schema id `nhms.gfs.delivery.v1`.
- New `workers/data_adapters/delivery_record.py`: the read / validate / write helpers of #3553 moved out of `ifs_adapter.py` and parameterised by schema id, label and logger (as `download_progress.py` did for the progress file in #3550). The IFS adapter keeps its two call names bound to its own format; its `download_plan`, its file's bytes and its log records do not change.
- `workers/data_adapters/cli.py::_download` (GFS): the success JSON gains `delivered_by` (files fetched in this pass per backend, counted by distinct `local_key`), as `_download_ifs` has.
- Spec `gfs-data-acquisition`: one ADDED requirement. Docs: the runbook passage that names the JSON files of a raw cycle directory; the note on the GFS download in the module doc and in the research note that mirrors it.

## Must preserve

- `source_policy_identity()`, `source_object_identity`, `manifest_digest`, `remote_url` / `remote_identity`, `manifest.json`: nothing derived from the delivering backend reaches them. The literal digest pin of `tests/test_gfs_adapter_fails_fast.py` passes unedited.
- Trust in a completed cycle and in a resumed pass (`_trusted_prior_source_object_identity`, the #3550 progress file): the same with, without, or with a damaged `delivery.json`.
- Every download result, cycle status, retry count and byte on disk: a `delivery.json` that cannot be read or written costs warnings only.
- The IFS delivery file: bytes, merge semantics, warnings (logger name, level, text), `delivered_by`. Every IFS test passes unedited.
- The existing keys of the GFS CLI JSON; the failed-download path (stderr, exit 1, no JSON); the ERA5 CLI.
- Backend order, cooldown, the NOMADS breaker and throttle, retry counts.

## Out of scope

- An INFO log line on success. The issue asked for one "as #3553 did"; #3553 did not add one (its design lists it as a non-goal) and neither adapter logs at INFO. Recorded as a deviation from the issue text.
- Writing the label into the manifest or any identity; an upstream `expected_checksum` for GFS; a consumer of the file; back-fill for cycles already on disk.
- Getting the APCP idx selector to the converter (#3567); the ERA5 adapter.
- Deploying to node-27 (second rollout batch).

## Triage

Fixture level: expanded (design.md) — a shared module is extracted from code that production runs today, a new file appears in production raw directories, and identity digests must provably not move.
Risk packs: Public API / CLI; File IO / overwrite; Schema / field names; Secrets (labels only); Error handling; Legacy compatibility (IFS behaviour, identity digests); Documentation. Not selected: Concurrency (one writer per source under the runner's lock), Config, Resource limits, Release.
