# gfs-data-acquisition Specification

## Purpose
Define the GFS adapter's acquisition contract: discovery of the four daily cycles and their availability, a download
manifest covering the seven required variables across the forecast hours, raw GRIB2 download into object
storage, and checksum verification. Guarantee idempotent re-runs, and failure handling that records cycle status and
retry counts without committing partial files.

## Requirements

### Requirement: Cycle discovery

The GFS adapter SHALL implement `discover_cycles()` to identify available GFS forecast cycles for a given date. It MUST return the four standard NOAA/NCEP issuance hours (00, 06, 12, 18 UTC) and indicate whether each cycle's data is available on the remote server.

#### Scenario: Discover all four cycles for a given date

- **WHEN** `discover_cycles(date="2026-05-07")` is called
- **THEN** the adapter returns exactly four cycle entries: `2026050700`, `2026050706`, `2026050712`, `2026050718`
- **THEN** each entry includes a `cycle_time` (ISO 8601), `cycle_hour` (0/6/12/18), and `available` boolean flag
- **THEN** for each available cycle, a `met.forecast_cycle` row is upserted with `cycle_id` (PK), `source_id` (FK), `cycle_time`, `issue_time`, and `status='discovered'` (met.cycle_status ENUM)

#### Scenario: Cycle availability reflects remote server state

- **WHEN** `discover_cycles()` is called and the 18Z cycle has not yet been published by NOAA
- **THEN** cycles 00, 06, 12 are marked `available=true`
- **THEN** cycle 18 is marked `available=false`

#### Scenario: Cycle discovery populates met.data_source on first run

- **WHEN** `discover_cycles()` runs and no `met.data_source` record exists for GFS
- **THEN** a new `met.data_source` row is inserted with `source_id` (PK), `source_name="gfs"`, `source_type="forecast"`, `status='enabled'` (met.source_status ENUM), `native_format="GRIB2"`, and `adapter_name="gfs_adapter"`

---

### Requirement: Manifest generation

The GFS adapter SHALL implement `build_manifest()` to produce a download manifest for a specific forecast cycle. The manifest MUST enumerate all required GRIB2 files covering the 7 variables across the configured forecast hour range, including expected file paths, variable names, time range, and expected checksums (when available from the provider).

#### Scenario: Build manifest for a complete cycle

- **WHEN** `build_manifest(cycle_time="2026050700", forecast_hours=[0, 3, 6, ..., 168])` is called (M1 default: 7 days, step 3h)
- **THEN** the manifest contains one entry per forecast-hour per required variable
- **THEN** each entry includes `remote_url`, `local_key` (matching `raw/gfs/2026050700/` prefix), `variable`, `forecast_hour`, and `expected_checksum` (if available)
- **THEN** the manifest is persisted at `manifest_uri` recorded on the `met.forecast_cycle` row

#### Scenario: Manifest of a completed cycle is not overwritten

- **WHEN** `build_manifest()` is called for a cycle whose `met.forecast_cycle` row has `status='raw_complete'`, whose recorded `manifest_uri` is the manifest's URI, and whose manifest object exists
- **THEN** the stored manifest is not replaced: it records the checksum of every raw file as observed when the cycle completed, which is what the idempotency check compares against
- **THEN** the returned manifest is built from the current configuration and the cycle row is registered as usual

#### Scenario: Manifest includes all 7 required variables

- **WHEN** a manifest is generated for any cycle
- **THEN** the manifest covers variables: `tmp2m`, `apcp`, `rh2m`, `u10m`, `v10m`, `pressfc`, `dswrf`
- **THEN** no extra variables are included beyond the configured set

#### Scenario: Manifest records time range metadata

- **WHEN** the manifest is built
- **THEN** it includes `cycle_time`, `first_forecast_hour`, `last_forecast_hour`, `variable_count`, and `total_file_count` in its header metadata

### Requirement: Raw download

The GFS adapter SHALL implement `download_plan()` to download GRIB2 files from NOAA servers according to a manifest. Raw files MUST be stored at `raw/{source}/{cycle_time}/` in the configured S3-compatible object storage. The adapter SHALL NOT wait inside a download command for a file that is not published yet: when no source can deliver a file, the download fails at once and the next scheduled run retries it.

#### Scenario: Download all files in a manifest

- **WHEN** `download_plan(manifest)` is called with a valid manifest
- **THEN** the `met.forecast_cycle` record transitions to `status='downloading'` (met.cycle_status ENUM)
- **THEN** each GRIB2 file listed in the manifest is downloaded and stored at `raw/gfs/{cycle_time}/{filename}`
- **THEN** the download progress is trackable (files completed / total files)

#### Scenario: A forecast hour is not published yet (fails at once)

- **WHEN** `download_plan()` is called and every source that was asked answers that a file does not exist yet, and no source was skipped or circuit-broken
- **THEN** the adapter does not wait for the file to be published
- **THEN** the pass ends with `status='failed_download'` and `error_code='HTTP_404'`
- **THEN** the files stored earlier in the pass stay stored, and the next download of the cycle fetches only the missing files (see "An unfinished GFS download pass SHALL keep the files it has already stored")

#### Scenario: Forecast cycle record is written to database

- **WHEN** all files for a cycle are successfully downloaded
- **THEN** a `met.forecast_cycle` record is created or updated with `cycle_id` (PK), `source_id` (FK to met.data_source), `cycle_time`, `issue_time`, `status='raw_complete'` (met.cycle_status ENUM), and `manifest_uri`
- **THEN** `retry_count` is set to 0 on success

### Requirement: Download verification

The GFS adapter SHALL implement `verify_manifest()` to verify the integrity of all downloaded files against the manifest. Verification MUST check file existence, file size, and checksum (MD5 or SHA-256). Every output file MUST carry a `quality_flag`.

#### Scenario: All files pass verification

- **WHEN** `verify_manifest(manifest)` is called after a successful download
- **THEN** each file's checksum matches the manifest expectation
- **THEN** the overall verification result is `passed`
- **THEN** `status='raw_complete'` is confirmed on the `met.forecast_cycle` record

#### Scenario: Corrupted file detected during verification

- **WHEN** `verify_manifest()` finds a file whose checksum does not match
- **THEN** the file is flagged and the specific file path and expected vs. actual checksum are reported
- **THEN** the overall verification result is `partial_fail` with a list of failed files

#### Scenario: Missing file detected during verification

- **WHEN** `verify_manifest()` finds that a file listed in the manifest does not exist in object storage
- **THEN** the file is reported as missing
- **THEN** the `met.forecast_cycle` record is updated with `status='failed_download'` (met.cycle_status ENUM), `error_code` and `error_message` describing the missing file

---

### Requirement: Idempotent execution

The GFS adapter MUST be idempotent: re-running any operation for a cycle that has already been successfully processed, under the same source policy, with its raw files unchanged and its stored manifest readable, SHALL NOT re-download or overwrite data, and SHALL NOT create duplicate database records.

#### Scenario: Skip download when files already exist with matching checksum

- **WHEN** `download_plan()` is called for a cycle whose files already exist in object storage with matching checksums
- **THEN** no files are re-downloaded
- **THEN** the adapter returns status `already_done` for each file
- **THEN** total download byte count is zero
- **THEN** for a cycle that is already `raw_complete`, the checksums compared against are the ones recorded in the manifest stored before this command, and the manifest file is not rewritten when its content does not change

#### Scenario: Skip cycle record creation when already exists

- **WHEN** the adapter processes a cycle that already has a `met.forecast_cycle` record with `status='raw_complete'`
- **THEN** no new database record is inserted
- **THEN** the existing record is not modified

#### Scenario: Re-download triggered only when checksum mismatch detected

- **WHEN** a file exists in object storage but its checksum does not match the manifest
- **THEN** the file is re-downloaded and overwritten
- **THEN** the `met.forecast_cycle` record is updated to reflect the re-verification result

#### Scenario: Raw file of a completed cycle changed in place

- **WHEN** a raw file of a `raw_complete` cycle is replaced by different bytes after completion, of the same size or not, and the download command runs again
- **THEN** that file is not trusted and is downloaded again, and the other files are not
- **THEN** the stored manifest records the checksum of the bytes on disk

#### Scenario: Completed cycle re-run under a different source policy

- **WHEN** the current source policy differs from the one in the stored manifest of a `raw_complete` cycle and the download command runs for that cycle
- **THEN** none of its files is trusted and all are downloaded again
- **THEN** the manifest is written with the new policy, and a further run returns `already_done`

### Requirement: Error handling

The GFS adapter MUST handle common failure modes gracefully: source unavailability, network errors, partial downloads, and corrupt files. Errors MUST be logged with sufficient context for diagnosis and MUST NOT leave the system in an inconsistent state.

#### Scenario: Source server is unreachable

- **WHEN** the NOAA/NCEP server is unreachable during `download_plan()`
- **THEN** the adapter retries with exponential backoff (configurable max retries, default 3)
- **THEN** if all retries fail, the adapter raises a descriptive exception including the URL and error details
- **THEN** the `met.forecast_cycle` record is set to `status='failed_download'` (met.cycle_status ENUM) with `retry_count` reflecting total attempts, `error_code` and `error_message` capturing the failure details
- **THEN** the failure is logged to `ops.audit_log`

#### Scenario: Partial download due to network interruption

- **WHEN** a download is interrupted mid-transfer
- **THEN** the partially downloaded file is not committed to object storage (or is cleaned up)
- **THEN** the files stored before the interruption stay in object storage and the cycle stays unfinished (`discovered` or `downloading` if the process was killed, `failed_download` if the pass ended with an error)
- **THEN** a subsequent download of the same cycle with the same source policy fetches only the files that have no matching record in the cycle's progress file (see "An unfinished GFS download pass SHALL keep the files it has already stored")

#### Scenario: HTTP 404 for expected file

- **WHEN** every source that could be asked answers HTTP 404 (or has no index record) for a specific GRIB2 file during download, and no source was skipped or circuit-broken
- **THEN** the file's result is `failed` with `error_code='HTTP_404'`
- **THEN** the `met.forecast_cycle` record is updated with `status='failed_download'`, `error_code='HTTP_404'`, and an `error_message` that names the file (its storage key, which carries the forecast hour) and the sources that were asked
- **THEN** the download command exits non-zero and reports that error on stderr

### Requirement: An unfinished GFS download pass SHALL keep the files it has already stored

For a cycle that has no `met.forecast_cycle` row yet or whose row is `discovered`, `downloading` or `failed_download` when the pass starts, the GFS download SHALL record every raw file after it has been stored — its key, size and sha256, together with the cycle and the digest of the pass's source policy (`source_policy`) — in the progress file `download-progress.json` in that cycle's raw directory. For such a cycle the next pass SHALL treat a stored file as done, without fetching it again, when all of the following hold: the progress file belongs to the same source, the same cycle and the same source policy digest; it has a record for the file's key; and the stored file's size and sha256 equal the record.

A file without a record, a file that does not match its record, and every file when the progress file is unusable (missing, unparseable, of another schema, source, cycle or policy digest, or with a malformed record) SHALL be fetched again and overwritten; an unusable progress file SHALL NOT fail the pass. A pass that starts on any other status (`raw_complete`, `canonical_ready` and later) SHALL NOT read, write or delete the progress file, and its behaviour SHALL NOT depend on one being present; a file trusted through the stored manifest's identity SHALL NOT be written down as a progress record. Files are counted per distinct `local_key` (all variables of a forecast hour share one bundle file).

A record SHALL also carry the idx selector metadata the fetch produced for that bundle, and a pass that treats a file as done on the strength of its record SHALL put that metadata back into the manifest, so that the manifest stored when the cycle reaches `raw_complete` carries the same selector metadata for every bundle whether the cycle was downloaded in one pass or in several.

A failure to write the progress file SHALL NOT fail the download or remove a stored raw file; the pass stops recording. A pass that used the progress file SHALL delete it once every file of the cycle is in place, before verification; from then on no later download trusts files on its strength, whether verification passes or not. A failure to delete it SHALL NOT fail the pass.

#### Scenario: Resume after an interruption

- **WHEN** a download pass is interrupted after storing k files and the cycle is left unfinished
- **AND** the next pass runs with the same source policy
- **THEN** those k files are reported `already_done` and only the missing files are fetched
- **THEN** `verify_manifest` passes and the cycle reaches `raw_complete`
- **THEN** the stored manifest carries, for every bundle, the selector metadata its fetch produced — the same as after a download in a single pass

#### Scenario: A file without a matching record

- **WHEN** a stored file has no record, or its size or sha256 differs from its record
- **THEN** that file is fetched again and overwritten
- **THEN** the files whose records match are still `already_done`

#### Scenario: The source policy changed

- **WHEN** the next pass runs with a different source policy (variables, bbox, forecast hours, backends, mirror URLs, selector policy, retry or cooldown settings)
- **THEN** no file is trusted on the strength of the progress file and every file is fetched again

#### Scenario: Interrupted after a file was stored but before it was recorded

- **WHEN** a pass is interrupted between storing a file and recording it
- **THEN** the next pass fetches that file again

#### Scenario: The progress file cannot be written

- **WHEN** writing the progress file fails during a pass
- **THEN** the download continues and its result is unchanged
- **THEN** no stored raw file is removed and the pass makes no further attempt to record

#### Scenario: A completed cycle does not use the progress file

- **WHEN** a pass starts on a cycle whose row is `raw_complete` or a later status and a progress file is present
- **THEN** the progress file is neither read nor changed
- **THEN** the pass behaves exactly as it does without one

#### Scenario: The progress file is removed once every file is in place

- **WHEN** a pass on an unfinished cycle has every file in place, after its downloads or because nothing was missing
- **THEN** the progress file is deleted before verification

#### Scenario: Download run again after a later stage failed

- **WHEN** a cycle whose files were once complete is downloaded again after a later stage failed (the row is back to `discovered`)
- **THEN** there is no progress file and every file is fetched again

#### Scenario: Download run again after verification failed

- **WHEN** every file was in place but verification failed
- **THEN** the next pass does not trust any file on the strength of a progress file and fetches every file again

### Requirement: GFS download SHALL record the backend that delivered each file

For every file a GFS download pass fetches, the adapter SHALL record the name of the backend that delivered it (`s3`, `gcs`, `azure`, `ftpprd` or `nomads`), the SHA256 of the stored bytes and their size in `delivery.json` in the cycle's raw directory (`raw/gfs/{compact_cycle}/delivery.json`), one record per storage key. The file SHALL be kept after the cycle completes and SHALL be merged across passes, not rewritten: a file this pass did not fetch keeps the record it had. A record holds the configured backend name only; it SHALL NOT contain a mirror base URL, a resolved URL, a query string or any credential.

`delivery.json` SHALL NOT take part in any trust, readiness or verification decision and SHALL NOT enter the manifest, `source_policy` or `source_object_identity`: with the same configuration and the same bytes on disk, the manifest, its digests and the decision to trust a stored cycle SHALL be the same whether `delivery.json` exists, is missing or is damaged. A failure to read or write `delivery.json` SHALL be logged as a warning (at most one about reading and one about writing per pass) and SHALL NOT change any file's download result, the cycle status or the retry count, and SHALL NOT delete a stored file; a `delivery.json` the object store cannot read SHALL NOT be overwritten. Recording SHALL NOT depend on the download progress file: a completed cycle that fetches a missing file again is recorded too.

A record whose SHA256 differs from the file on disk is stale, and a reader SHALL ignore it. The download command's success output SHALL carry the number of files fetched in this pass per backend, counted by file and not by manifest entry.

#### Scenario: A later backend delivers the file

- **GIVEN** the backends ahead in the configured order do not deliver a file (a 404 or no index record, a network error, a rate limit, a cooldown or an open circuit breaker)
- **WHEN** a later backend delivers it
- **THEN** the file's record in `delivery.json` names the backend that delivered it, with the SHA256 and size of the stored bytes

#### Scenario: The record is kept when the cycle completes

- **WHEN** every file of a cycle has been downloaded
- **THEN** the progress file is removed and `delivery.json` stays, with one record per file this system downloaded

#### Scenario: A resumed pass keeps the earlier records

- **GIVEN** an earlier pass stored some files and was interrupted, and `delivery.json` holds their records
- **WHEN** the next pass fetches only the remaining files
- **THEN** the earlier records are unchanged and each newly fetched file gains a record

#### Scenario: Manifest, digests and trust do not depend on the record

- **GIVEN** a completed cycle with unchanged raw files
- **WHEN** `delivery.json` is present, removed, or replaced by unreadable content, and the download is run again
- **THEN** no file is fetched, the cycle stays `raw_complete`, and `manifest.json`, `source_policy` and `source_object_identity` are the same in all three cases

#### Scenario: Writing the record fails

- **WHEN** writing `delivery.json` fails
- **THEN** one warning is logged and the pass records no further deliveries
- **AND** every file is downloaded as usual, the cycle reaches `raw_complete`, and no stored file is deleted

#### Scenario: An existing delivery.json cannot be read

- **WHEN** the object store fails while reading an existing `delivery.json`
- **THEN** one warning is logged, the pass does not write `delivery.json`, and the existing file is not overwritten

#### Scenario: The download command reports files per backend

- **WHEN** a download command ends successfully
- **THEN** its JSON output carries the number of files each backend delivered in this pass, and an empty object when nothing was fetched

#### Scenario: A completed cycle fetches one file again

- **GIVEN** a `raw_complete` cycle with one raw file missing from the store
- **WHEN** the download command fetches that file again
- **THEN** its record in `delivery.json` is replaced by the backend that delivered it now, and the other files' records are unchanged

### Requirement: The GFS manifest SHALL carry each variable's selected index record on that variable's entry

When a GFS file is fetched from a cloud mirror, the adapter selects one index record per variable. The stored manifest SHALL carry that selection on every manifest entry of the file, for the entry's own variable, under `idx_selector` (the step range, and for precipitation whether the record is the accumulation since the cycle start or a single interval bucket); the per-file map `idx_selectors` SHALL remain on the file's first entry. For a file fetched from a cloud mirror, a consumer that converts one variable SHALL be able to read that variable's selection from that variable's entry alone.

This SHALL hold however many passes a cycle takes: entries of files kept from an interrupted pass, and entries of files left in place when a completed cycle fetches another file again, SHALL keep the selections recorded when those files were fetched, as far as the stored manifest or progress record still holds them. A selection SHALL NOT be carried over to a file that is fetched again, from a manifest stored under a different source policy, or from an untrusted progress record. A file delivered by NOMADS, which selects on the server, has no selection. Selections SHALL NOT enter `source_policy`, `source_object_identity` or any identity digest, and recording them SHALL NOT cause a manifest write on a completed cycle that has nothing to fetch.

#### Scenario: Every entry of a fetched file carries its own selection

- **WHEN** a file with several variables is fetched from a cloud mirror
- **THEN** each of its manifest entries carries the index record selected for that entry's variable, and the first entry also carries the map of all of them

#### Scenario: Precipitation published only as an interval bucket

- **GIVEN** a forecast hour whose index has no accumulation-since-cycle-start record for precipitation, only one interval bucket
- **WHEN** the cycle is downloaded and its precipitation is converted
- **THEN** the precipitation entry of that hour says `interval_bucket` with the bucket's step range
- **AND** the conversion treats the value as an interval amount and does not subtract the previous hour's accumulation

#### Scenario: Cycle finished over several passes

- **GIVEN** a pass stored some files and was interrupted
- **WHEN** a later pass completes the cycle
- **THEN** the stored manifest is the same as if one pass had downloaded everything, selections on every entry included

#### Scenario: A completed cycle fetches one file again

- **GIVEN** a completed cycle with one raw file missing from the store
- **WHEN** the download fetches that file again
- **THEN** the entries of the other files keep their selections, and the entries of the fetched file carry the selection made by this fetch

#### Scenario: Selections are not inherited across a source policy change

- **GIVEN** a completed cycle whose stored manifest was written under a different source policy
- **WHEN** the download runs again
- **THEN** no selection is taken from the stored manifest

#### Scenario: A completed cycle with nothing to fetch

- **WHEN** the download runs again on a completed cycle whose files are all in place
- **THEN** the stored manifest is not rewritten
