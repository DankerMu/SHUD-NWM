## MODIFIED Requirements

### Requirement: Config generation

The adapter MUST generate or modify a `.cfg.para` configuration file that sets the correct simulation time window and output configuration. The `start_time` and `end_time` MUST match the forcing data coverage. `INIT_MODE` follows what workspace preparation staged, which sets `runtime.init_mode` before the configuration is generated: `3` when an initial state was staged for the run (a warm-start snapshot, or the model package's own initial condition), `1` when none was (a cold start, which includes a run whose named state was rejected and fell back). Outside SHUD project mode the adapter drops every template line that mentions `.cfg.ic`; in SHUD project mode the template's lines are kept and a staged initial state lands as `<project>.cfg.ic` in the model input directory.

#### Scenario: Generate .cfg.para with correct time window

- **WHEN** the adapter prepares a forecast run with forcing covering `2024-01-01T00:00Z` to `2024-01-08T00:00Z`
- **THEN** `<project>.cfg.para` MUST be written to the model input directory: `runs/{run_id}/input/`, or the project's subdirectory of it in SHUD project mode
- **THEN** the `START_TIME` parameter MUST be set to the forcing start time
- **THEN** the `END_TIME` parameter MUST be set to the forcing end time
- **THEN** the `OUTPUT_DIR` parameter MUST point to `runs/{run_id}/output/`
- **THEN** the `MODEL_OUTPUT_INTERVAL` parameter MUST be set to the configured time step (default: 1440 minutes for daily output)

#### Scenario: Cold-start mode sets init_state_id to NULL

- **WHEN** the adapter generates `.cfg.para` for a forecast run for which workspace preparation staged no initial state
- **THEN** outside SHUD project mode the configuration MUST NOT contain a line that mentions `.cfg.ic`
- **THEN** the `INIT_MODE` parameter MUST be set to `1`
- **THEN** in DB-backed mode the `hydro.hydro_run.init_state_id` column MUST be explicitly set to `NULL` (not omitted)

#### Scenario: Config generation uses template with variable substitution

- **WHEN** the adapter generates `.cfg.para`
- **THEN** it MUST use a base template from the model package and substitute only the time window, output directory, and run-specific parameters
- **THEN** model-specific parameters (mesh resolution, calibration coefficients) MUST be preserved from the original template

### Requirement: SHUD execution

The adapter MUST execute `shud` via `subprocess.run()` (or equivalent) and capture the exit code, stdout, and stderr. A non-zero exit code MUST be treated as a failure. The CLI entry point is `nhms-shud-runtime execute --manifest <manifest.json>`. The Slurm sbatch template `run_shud_forecast.sbatch` MUST define the execution environment.

#### Scenario: Successful shud execution

- **WHEN** `shud` is invoked with the prepared workspace and exits with code 0
- **THEN** stdout and stderr MUST be captured and written to `runs/{run_id}/logs/shud_stdout.log` and `runs/{run_id}/logs/shud_stderr.log`
- **THEN** in DB-backed mode the `hydro.hydro_run.status` MUST be updated from `running` to `succeeded`
- **THEN** in DB-backed mode the `hydro.hydro_run.updated_at` timestamp MUST be set

#### Scenario: shud exits with non-zero code

- **WHEN** `shud` exits with a non-zero exit code (e.g., segmentation fault, input error)
- **THEN** the adapter MUST capture stdout and stderr to log files
- **THEN** in DB-backed mode the `hydro.hydro_run.status` MUST be updated to `failed`
- **THEN** in DB-backed mode the `hydro.hydro_run.error_code` MUST be `SHUD_EXIT_<exit code>` and `hydro.hydro_run.error_message` MUST include the last 50 lines of stderr
- **THEN** the adapter CLI MUST exit with a non-zero code

#### Scenario: CLI invocation with manifest

- **WHEN** a user or Slurm job runs `nhms-shud-runtime execute --manifest manifest.json`
- **THEN** the adapter MUST read the run manifest JSON containing nested structure: `model.model_id`, `model.model_package_uri`, `forcing.forcing_uri`, `outputs.output_uri`, `source_id`, `cycle_time`, and `initial_state.ic_file_uri`
- **THEN** the adapter MUST execute the full sequence: workspace preparation → config generation → shud execution → output verification → result upload

### Requirement: Result upload to object storage

Upon successful execution and output verification, the adapter MUST upload all output files to `runs/{run_id}/output/` and all log files to `runs/{run_id}/logs/` in the object store rooted at `OBJECT_STORE_ROOT`. The upload MUST be atomic per file (written under a temporary name, then renamed). The adapter does not read an uploaded file back: an upload is done when it raises no error, and one that still raises after its retries fails the run ("Upload retries on transient failure").

#### Scenario: Upload output and logs after successful run

- **WHEN** `shud` execution succeeds and output verification passes
- **THEN** all files in the local `runs/{run_id}/output/` directory MUST be uploaded under the object-store key `runs/{run_id}/output/`
- **THEN** all files in the local `runs/{run_id}/logs/` directory MUST be uploaded under the object-store key `runs/{run_id}/logs/`
- **THEN** in DB-backed mode the `hydro.hydro_run.output_uri` MUST be set to the URI of the output directory, which is the configured `OBJECT_STORE_PREFIX` followed by `/runs/{run_id}/output/` (the bare key when no prefix is configured)
- **THEN** in DB-backed mode the `hydro.hydro_run.log_uri` MUST be set to the URI of the logs directory, built the same way from `runs/{run_id}/logs/`

#### Scenario: Upload retries on transient failure

- **WHEN** an upload to object storage fails with a transient error (e.g., connection timeout)
- **THEN** the adapter MUST retry the upload up to 3 times with exponential backoff
- **THEN** if all retries fail, the run MUST fail with `UPLOAD_FAILED`, and in DB-backed mode the `hydro.hydro_run.status` MUST be set to `failed` with `error_code` and `error_message` recorded

#### Scenario: Upload logs even on failed run

- **WHEN** `shud` execution fails (non-zero exit code)
- **THEN** the adapter MUST still upload log files (`shud_stdout.log`, `shud_stderr.log`) to `runs/{run_id}/logs/`
- **THEN** this ensures post-mortem debugging is possible from the central store

### Requirement: Run record management

In DB-backed mode the adapter MUST create and maintain a `hydro.hydro_run` record. Required columns: `run_id` (PK), `run_type` (hydro.run_type ENUM, value `'forecast'`), `scenario_id`, `model_id` (FK), `basin_version_id` (FK), `forcing_version_id` (FK), `init_state_id` (NULL unless the run's initial state carries a state id; a cold start has none), `source_id` (FK), `cycle_time`, `start_time`, `end_time`, `status` (hydro.run_status ENUM), `slurm_job_id`, `run_manifest_uri`, `output_uri`, `log_uri`, `error_code`, `error_message`, `created_at`, `updated_at`. Status transitions follow the hydro.run_status ENUM: `created` → `staged` → `submitted` → `running` → `succeeded` (or `failed` at any stage). Each status transition MUST update `updated_at`. The `run_id` MUST follow the ID convention.

The clauses above, and every other clause of this capability that writes `hydro.hydro_run` — the status transitions, the `failed` status with `error_code` / `error_message`, and the `output_uri` / `log_uri` columns named by "Result upload to object storage" — apply to DB-backed mode only. In the DB-free runtime (`NHMS_SHUD_DB_FREE` or `NHMS_SCHEDULER_DB_FREE_REQUIRED` set to `1`, `true`, `yes` or `on`, with no repository injected and no dry run) the adapter MUST NOT write a `hydro.hydro_run` row and MUST NOT open a database connection: its run-record repository is the no-op `DbFreeHydroRunRepository` and it builds no state manager.

#### Scenario: Run record lifecycle for a successful forecast

- **WHEN** the adapter starts processing a forecast run
- **THEN** a `hydro.hydro_run` record MUST be inserted with `status = 'created'`, `created_at = now()`, `updated_at = now()`
- **THEN** the record MUST include `run_type = 'forecast'`, `model_id`, `basin_version_id`, `forcing_version_id`, `source_id`, `cycle_time`, `start_time`, `end_time`, and `run_manifest_uri`
- **THEN** `init_state_id` MUST be explicitly set to `NULL` for a cold-start run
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
- **THEN** the manifest MUST be a nested JSON structure containing: `model.model_id`, `model.model_package_uri`, `forcing.forcing_uri`, `outputs.output_uri`, `source_id`, `cycle_time`, and `initial_state.ic_file_uri` (null for a cold-start run)
