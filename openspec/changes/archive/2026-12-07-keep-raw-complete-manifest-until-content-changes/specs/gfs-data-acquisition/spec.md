## MODIFIED Requirements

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
