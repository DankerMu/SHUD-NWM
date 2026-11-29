## MODIFIED Requirements

### Requirement: Run record management

In DB-backed mode the adapter MUST create and maintain a `hydro.hydro_run` record. Required columns: `run_id` (PK), `run_type` (hydro.run_type ENUM, value `'forecast'`), `scenario_id`, `model_id` (FK), `basin_version_id` (FK), `forcing_version_id` (FK), `init_state_id` (NULL for M1 cold-start), `source_id` (FK), `cycle_time`, `start_time`, `end_time`, `status` (hydro.run_status ENUM), `slurm_job_id`, `run_manifest_uri`, `output_uri`, `log_uri`, `error_code`, `error_message`, `created_at`, `updated_at`. Status transitions follow the hydro.run_status ENUM: `created` → `staged` → `submitted` → `running` → `succeeded` (or `failed` at any stage). Each status transition MUST update `updated_at`. The `run_id` MUST follow the ID convention.

The clauses above, and every other clause of this capability that writes `hydro.hydro_run` — the status transitions, the `failed` status with `error_code` / `error_message`, and the `output_uri` / `log_uri` columns named by "Result upload to object storage" — apply to DB-backed mode only. In the DB-free runtime (`NHMS_SHUD_DB_FREE` or `NHMS_SCHEDULER_DB_FREE_REQUIRED` set to `1`, `true`, `yes` or `on`, with no repository injected and no dry run) the adapter MUST NOT write a `hydro.hydro_run` row and MUST NOT open a database connection: its run-record repository is the no-op `DbFreeHydroRunRepository` and it builds no state manager.

#### Scenario: Run record lifecycle for a successful forecast

- **WHEN** the adapter starts processing a forecast run
- **THEN** a `hydro.hydro_run` record MUST be inserted with `status = 'created'`, `created_at = now()`, `updated_at = now()`
- **THEN** the record MUST include `run_type = 'forecast'`, `model_id`, `basin_version_id`, `forcing_version_id`, `source_id`, `cycle_time`, `start_time`, `end_time`, and `run_manifest_uri`
- **THEN** `init_state_id` MUST be explicitly set to `NULL` for M1 cold-start runs
- **THEN** when workspace is prepared, status MUST transition to `staged` and `updated_at` MUST be set
- **THEN** when the Slurm job is submitted, status MUST transition to `submitted`, `slurm_job_id` MUST be recorded, and `updated_at` MUST be set
- **THEN** when `shud` begins execution, status MUST transition to `running` and `updated_at` MUST be set
- **THEN** when execution and upload complete, status MUST transition to `succeeded`, `output_uri` and `log_uri` MUST be set, and `updated_at` MUST be set

#### Scenario: Run record lifecycle for a failed forecast

- **WHEN** `shud` fails during execution
- **THEN** status MUST transition to `failed`
- **THEN** `updated_at` MUST be set to the current time
- **THEN** `error_code` MUST store a structured error code (e.g., the exit code) and `error_message` MUST contain a description of the failure (stderr excerpt)

#### Scenario: Run record is created before any work begins

- **WHEN** the adapter, in DB-backed mode, receives a manifest and begins workspace preparation
- **THEN** the `hydro.hydro_run` record MUST be inserted with `status = 'created'` BEFORE any file downloads or execution begins
- **THEN** this ensures that even if workspace preparation crashes, the run attempt is recorded in the database

#### Scenario: Run manifest structure

- **WHEN** the adapter writes the run manifest to `run_manifest_uri`
- **THEN** the manifest MUST be a nested JSON structure containing: `model.model_id`, `model.model_package_uri`, `forcing.forcing_uri`, `outputs.output_uri`, `source_id`, `cycle_time`, and `initial_state.ic_file_uri` (NULL for M1)
