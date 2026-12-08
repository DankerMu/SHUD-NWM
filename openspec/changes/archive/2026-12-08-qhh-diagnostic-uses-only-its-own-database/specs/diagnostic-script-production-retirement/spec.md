## ADDED Requirements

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
