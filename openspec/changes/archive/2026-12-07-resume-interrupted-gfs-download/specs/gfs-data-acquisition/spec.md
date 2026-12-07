## ADDED Requirements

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

## MODIFIED Requirements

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

- **WHEN** a specific GRIB2 file returns HTTP 404 during download
- **THEN** the adapter logs a warning with the file URL and forecast hour
- **THEN** the file is marked as `unavailable` in the download status
- **THEN** the `met.forecast_cycle` record is updated with `status='failed_download'`, `error_code='HTTP_404'`, and `error_message` including the missing file URL
