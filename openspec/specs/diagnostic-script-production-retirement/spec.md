# diagnostic-script-production-retirement Specification

## Purpose
Keep the QHH diagnostic scripts out of the production path: a guardrail test fails if the scheduler or chain would
invoke them, retained scripts are marked diagnostic-only with a stated smoke command and pass condition, and the
production runtime manifest is assembled by the chain with the selected initial state and init mode rather than by the
QHH manifest script's hardcoded packaged state.

## Requirements

### Requirement: An enforceable guardrail proves production excludes QHH scripts
A guardrail artifact (test) SHALL prove that the production scheduler/chain path does not invoke QHH
diagnostic scripts. (m20 already states production must not depend on QHH scripts; m24 adds the
enforceable check, not a restated contract.)

#### Scenario: Guardrail asserts no QHH script invocation
- **WHEN** the guardrail test scans/executes the production cohort path
- **THEN** it asserts no call to `scripts/run_qhh_cycle.sh`, `scripts/run_qhh_continuous.py`, or
  `scripts/create_qhh_shud_manifest.py`
- **AND** the test fails if any production code path would invoke them.

#### Scenario: Retained diagnostic scripts have a defined smoke condition
- **WHEN** the diagnostic scripts are kept for manual debugging
- **THEN** their headers and docs/runbook mark them diagnostic-only and state a concrete smoke
  command with a minimal pass condition
- **AND** docs name the generic daemon as the supported production path.

### Requirement: Production manifest builder is the chain, not the QHH script
The production runtime manifest SHALL be produced by the chain's runtime-manifest assembly, not by
`scripts/create_qhh_shud_manifest.py` (which hardcodes the packaged calibrated state).

#### Scenario: Chain builds the warm-start-capable manifest
- **WHEN** a production forecast stage prepares its runtime manifest
- **THEN** the chain assembles it with the selected `initial_state.ic_file_uri` and `init_mode`
- **AND** the hardcoded packaged-state manifest from `create_qhh_shud_manifest.py` is not used in
  the production path.

### Requirement: Retained QHH diagnostic scripts SHALL refuse an object-store root outside their own run root

The QHH diagnostic cycle script and the QHH backend smoke script SHALL refuse to run when the object-store root they are given resolves — through symbolic links and parent references — to a place that is neither their run root nor below it. An object-store root that differs, as a string, from the run root SHALL be refused as well when its location or the run root's location cannot be verified; an object-store root that is not set, is empty, or is the very string of the run root is the run root itself and SHALL be accepted without being resolved. The refusal SHALL happen before either script creates a directory, writes a file or starts a download command, SHALL name the run root and the object-store root, and SHALL end with a non-zero exit code.

#### Scenario: Default object root

- **GIVEN** no object-store root is set
- **WHEN** either script starts
- **THEN** the guard passes and the script goes on as before

#### Scenario: Object root outside the run root

- **GIVEN** an object-store root that is an absolute path outside the run root
- **WHEN** either script starts
- **THEN** it exits non-zero with a line naming both paths, no download command is started and nothing is created under the outside path

#### Scenario: Outside root reached through a link or a parent reference

- **GIVEN** an object-store root written below the run root that a symbolic link or a `..` component leads outside it
- **WHEN** either script starts
- **THEN** it refuses in the same way

#### Scenario: Object root below the run root that does not exist yet

- **GIVEN** an object-store root that is a not-yet-existing directory below the run root
- **WHEN** either script starts
- **THEN** the guard passes

#### Scenario: Object root that cannot be verified

- **GIVEN** an object-store root whose path runs through something that exists and is not a directory, or whose not-yet-existing part contains a parent reference
- **WHEN** either script starts
- **THEN** it refuses in the same way

#### Scenario: Run root that cannot be verified, object root not given

- **GIVEN** a run root whose not-yet-existing part contains a parent reference, and no object-store root
- **WHEN** either script starts
- **THEN** the guard passes and the script fails or works as it did before the guard existed

### Requirement: Retained QHH diagnostic scripts SHALL use only the database their own helper started

`scripts/run_qhh_cycle.sh` and `scripts/run_qhh_backend_smoke.sh` SHALL decide, before they create anything and before their first interpreter call, whether they may use the `DATABASE_URL` they were started with. An unset or empty `DATABASE_URL` is not checked. Otherwise, in this order: inside a Slurm job, `QHH_DATABASE_VERIFIED=1` is accepted silently; `QHH_ALLOW_FOREIGN_DATABASE` exactly `1` is accepted without a comparison, with one line on standard error saying that the URL was not compared; otherwise the URL SHALL equal, as a string, the whole standard output (minus trailing newlines) of `scripts/local_pg.sh url` of the same checkout, and is then accepted silently. Any other outcome — a different URL, a helper that is missing, fails or prints nothing — SHALL be refused with one `BLOCKED` line on standard error and exit status 2. `scripts/run_qhh_continuous.py` SHALL apply the same order on the submit host before submitting to Slurm, SHALL set `QHH_DATABASE_VERIFIED=1` for the job itself and only when the comparison held, and SHALL NOT pass a `QHH_DATABASE_VERIFIED` inherited from its own environment to a job or to a local child. No line the scripts or the driver print on these paths SHALL contain either URL.

#### Scenario: The helper's own URL is accepted

- **WHEN** a script is started with `DATABASE_URL` equal to the output of `scripts/local_pg.sh url` and `QHH_ALLOW_FOREIGN_DATABASE` is not `1`
- **THEN** it proceeds without a line about the database

#### Scenario: Another database is refused before anything is written

- **WHEN** a script is started with a `DATABASE_URL` that differs from the helper's output, or while the helper prints nothing, `QHH_ALLOW_FOREIGN_DATABASE` is not `1`, and the script is not inside a Slurm job with `QHH_DATABASE_VERIFIED=1`
- **THEN** it exits 2 with one `BLOCKED` line on standard error that contains neither URL, and no directory has been created and no interpreter has been called

#### Scenario: The opt-in is explicit and visible

- **WHEN** a script is started with a non-empty `DATABASE_URL` and `QHH_ALLOW_FOREIGN_DATABASE=1`, and not inside a Slurm job with `QHH_DATABASE_VERIFIED=1`
- **THEN** it proceeds without calling the helper and prints one line on standard error saying that `DATABASE_URL` was not compared, without the URL

#### Scenario: No DATABASE_URL behaves as before

- **WHEN** a script is started without `DATABASE_URL`
- **THEN** the cycle script starts its helper when `QHH_AUTO_START_PG=1`, as before, and the smoke script records its blocked database gate and exits 0 as before

#### Scenario: The Slurm lane refuses a foreign database on the submit host

- **WHEN** `scripts/run_qhh_continuous.py` is about to submit with a `DATABASE_URL` that is not the helper's and without the opt-in
- **THEN** it refuses before submitting, and its message names the helper's remote mode and the opt-in and does not contain the URL

#### Scenario: The Slurm lane hands its verdict to the job

- **WHEN** the `DATABASE_URL` is the helper's and the opt-in is not set
- **THEN** the job is given `QHH_DATABASE_VERIFIED=1`, and the cycle script inside the job accepts it without running the helper

#### Scenario: A marker in the operator's shell does not reach the job

- **WHEN** the driver is started with `QHH_DATABASE_VERIFIED=1` already in its environment, a foreign `DATABASE_URL` and `QHH_ALLOW_FOREIGN_DATABASE=1`
- **THEN** the job's environment carries the opt-in and no marker, so the cycle script inside the job prints its not-compared line

### Requirement: Retained QHH diagnostic scripts SHALL NOT inherit publish roots

`scripts/run_qhh_cycle.sh` and `scripts/run_qhh_backend_smoke.sh` SHALL remove `NHMS_PUBLISHED_ARTIFACT_ROOT`, `NHMS_OBJECT_STORE_COPYBACK_ROOT` and `NHMS_PUBLISHED_ARTIFACT_URI_PREFIX` from their environment before they call their database helper, `uv` or an interpreter.

#### Scenario: An inherited publish root is not used

- **WHEN** a script is started with `NHMS_PUBLISHED_ARTIFACT_ROOT`, `NHMS_OBJECT_STORE_COPYBACK_ROOT` and `NHMS_PUBLISHED_ARTIFACT_URI_PREFIX` set to values outside its run root
- **THEN** none of the three is present in the environment of `scripts/local_pg.sh` or of any `uv` or interpreter call the script makes
