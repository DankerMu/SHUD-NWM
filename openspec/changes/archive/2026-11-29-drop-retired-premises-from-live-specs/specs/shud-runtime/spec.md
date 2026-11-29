## MODIFIED Requirements

### Requirement: Config generation

The adapter MUST generate or modify a `.cfg.para` configuration file that sets the correct simulation time window and output configuration. The `start_time` and `end_time` MUST match the forcing data coverage. For M1 (cold-start), no `.cfg.ic` initial condition file SHALL be referenced.

#### Scenario: Generate .cfg.para with correct time window

- **WHEN** the adapter prepares a forecast run with forcing covering `2024-01-01T00:00Z` to `2024-01-08T00:00Z`
- **THEN** a `.cfg.para` file MUST be written to `runs/{run_id}/input/`
- **THEN** the `START_TIME` parameter MUST be set to the forcing start time
- **THEN** the `END_TIME` parameter MUST be set to the forcing end time
- **THEN** the `OUTPUT_DIR` parameter MUST point to `runs/{run_id}/output/`
- **THEN** the `MODEL_OUTPUT_INTERVAL` parameter MUST be set to the configured time step (default: 1440 minutes for daily output)

#### Scenario: Cold-start mode sets init_state_id to NULL

- **WHEN** the adapter generates `.cfg.para` for an M1 forecast run
- **THEN** the configuration MUST NOT contain a reference to any `.cfg.ic` file
- **THEN** the `INIT_MODE` parameter (or equivalent) MUST be set to cold-start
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
- **THEN** in DB-backed mode the `hydro.hydro_run.error_code` MUST store the exit code and `hydro.hydro_run.error_message` MUST include the last 50 lines of stderr
- **THEN** the adapter CLI MUST exit with a non-zero code

#### Scenario: CLI invocation with manifest

- **WHEN** a user or Slurm job runs `nhms-shud-runtime execute --manifest manifest.json`
- **THEN** the adapter MUST read the run manifest JSON containing nested structure: `model.model_id`, `model.model_package_uri`, `forcing.forcing_uri`, `outputs.output_uri`, `source_id`, `cycle_time`, and `initial_state.ic_file_uri`
- **THEN** the adapter MUST execute the full sequence: workspace preparation → config generation → shud execution → output verification → result upload

### Requirement: Output completeness verification

After `shud` execution, the adapter MUST verify that the expected output files exist and are complete. The `.rivqdown` file MUST exist in the output directory. The row count of `.rivqdown` MUST match the expected number of time steps based on the simulation time window and output interval.

#### Scenario: Output file exists with correct row count

- **WHEN** `shud` completes successfully for a 7-day forecast with daily output (7 time steps)
- **THEN** the file `runs/{run_id}/output/{basin}.rivqdown` MUST exist
- **THEN** the file MUST contain a header row plus exactly 7 data rows (one per time step)
- **THEN** the verification MUST pass and execution continues to upload

#### Scenario: Output file is missing

- **WHEN** `shud` exits with code 0 but `.rivqdown` is not found in the output directory
- **THEN** the run MUST fail, and in DB-backed mode the adapter MUST set `hydro.hydro_run.status` to `failed`
- **THEN** the `error_code` MUST be set and `error_message` MUST indicate: "Output verification failed: .rivqdown file not found"

#### Scenario: Output file has incorrect row count

- **WHEN** `.rivqdown` exists but contains only 5 data rows instead of expected 7
- **THEN** the run MUST fail, and in DB-backed mode the adapter MUST set `hydro.hydro_run.status` to `failed`
- **THEN** the `error_message` MUST indicate the expected vs actual row count

### Requirement: Result upload to object storage

Upon successful execution and output verification, the adapter MUST upload all output files to `runs/{run_id}/output/` and all log files to `runs/{run_id}/logs/` in the object store rooted at `OBJECT_STORE_ROOT`. The upload MUST be atomic per file and the adapter MUST verify upload success.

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
