## MODIFIED Requirements

### Requirement: Raw download

The GFS adapter SHALL implement `download_plan()` to download GRIB2 files from NOAA servers according to a manifest. Raw files MUST be stored at `raw/{source}/{cycle_time}/` in the configured S3-compatible object storage. The adapter SHALL NOT wait inside a download command for a file that is not published yet: when no source can deliver a file, the download fails at once and the next scheduled run retries it.

#### Scenario: Download all files in a manifest

- **WHEN** `download_plan(manifest)` is called with a valid manifest
- **THEN** the `met.forecast_cycle` record transitions to `status='downloading'` (met.cycle_status ENUM)
- **THEN** each GRIB2 file listed in the manifest is downloaded and stored at `raw/gfs/{cycle_time}/{filename}`
- **THEN** the download progress is trackable (files completed / total files)

#### Scenario: Latency-aware polling for incomplete publications

- **WHEN** `download_plan()` is called and every source that was asked answers that a file does not exist yet, and no source was skipped or circuit-broken
- **THEN** the adapter does not wait for the file to be published
- **THEN** the pass ends with `status='failed_download'` and `error_code='HTTP_404'`
- **THEN** the files stored earlier in the pass stay stored, and the next download of the cycle fetches only the missing files (see "An unfinished GFS download pass SHALL keep the files it has already stored")

#### Scenario: Forecast cycle record is written to database

- **WHEN** all files for a cycle are successfully downloaded
- **THEN** a `met.forecast_cycle` record is created or updated with `cycle_id` (PK), `source_id` (FK to met.data_source), `cycle_time`, `issue_time`, `status='raw_complete'` (met.cycle_status ENUM), and `manifest_uri`
- **THEN** `retry_count` is set to 0 on success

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
