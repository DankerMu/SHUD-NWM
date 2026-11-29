# qhh-model-production-bootstrap Specification

## Purpose
Define the idempotent bootstrap that registers the processed QHH basin and SHUD package before scheduling: package and
model identity, one active runnable model instance, fixed forcing stations from
`qhh.tsd.forc`, and output river segment identities. Missing files, a station-count mismatch, duplicate active models
or unresolved output mappings block scheduling or parse readiness.

## Requirements

### Requirement: QHH processed basin package bootstrap
The system SHALL provide an idempotent production bootstrap path that imports the existing QHH processed Basins/SHUD package into database state before scheduler submission.

#### Scenario: Bootstrap imports QHH package identity
- **WHEN** the bootstrap runs with `NHMS_BASINS_ROOT` containing `qhh/input/qhh/qhh.tsd.forc`
- **THEN** it records or verifies the QHH basin package, basin version, model id, project name, manifest/checksum identity, and package root
- **AND** it does not rebuild the watershed package or require rSHUD during a production forecast cycle.

#### Scenario: Bootstrap is idempotent
- **WHEN** the bootstrap is run repeatedly against the same QHH package identity
- **THEN** it updates existing compatible records instead of creating duplicate active model, station, or output identity rows
- **AND** it reports unchanged, created, and updated counts.

#### Scenario: Missing package blocks scheduler readiness
- **WHEN** the QHH package root or required SHUD project files are missing
- **THEN** the bootstrap records a blocked result with the missing file names
- **AND** the scheduler does not submit QHH work for that model.

### Requirement: Active QHH model instance
The scheduler SHALL discover QHH only through an active production model instance published in the scheduler's model registry. The production scheduler of the compute role reads that registry from the DB-free file registry manifest named by `NHMS_SCHEDULER_REGISTRY_MANIFEST`, not from a database.

#### Scenario: Active model contains scheduler-required fields
- **WHEN** `scripts/publish_scheduler_file_registry.py` publishes the QHH model from the Basins source tree into the registry manifest
- **THEN** the manifest row is active (`active_flag` true, `lifecycle_state` `active`) and exposes scheduler-required `model_id`, `basin_id`, `basin_version_id`, `river_network_version_id`, `model_package_uri`, and `shud_code_version`
- **AND** its `resource_profile` marks the model runnable and includes the minimum QHH runtime/display metadata needed by production planning.

#### Scenario: Active model candidate exists
- **WHEN** the registry manifest named by `NHMS_SCHEDULER_REGISTRY_MANIFEST` holds the active QHH row
- **THEN** production scheduler candidate discovery can resolve model id, basin version, river network version, package URI/root, SHUD project name, and resource profile
- **AND** the candidate identity is stable across repeated scheduler scans
- **AND** a `core.model_instance` row written by the bootstrap does not, by itself, make the scheduler of the compute role discover the model.

#### Scenario: Plan production discovers published QHH
- **WHEN** `nhms-pipeline plan-production --model-id <qhh_model_id>` runs after the registry manifest was published with the QHH row
- **THEN** candidate evidence includes the QHH model
- **AND** the model is not excluded with `not_shud_model`, `not_runnable`, or `incomplete_model_metadata`.

#### Scenario: No active model leaves the pass with nothing to evaluate
- **WHEN** the registry manifest holds no active model row, QHH included
- **THEN** scheduler evidence reports `active_model_count=0` and `counts.selected_model_count=0`, with no candidate and no blocked candidate; the pass is not blocked on that account, because a registry with no active row is still `ready`, not `blocked`
- **AND** `list-operator-actions` classifies that pass with reason `no_models_evaluated`, which is where an empty registry becomes visible to the operator
- **AND** the pass evidence carries `production_ready: false`, as the evidence of every pass does.

#### Scenario: Duplicate active model rejected
- **WHEN** two active rows of the registry manifest share a `model_package_uri` or a package checksum
- **THEN** scheduler discovery excludes each of those rows with reason `duplicate_active_model_identity`, and a manifest that repeats a `model_id` is refused by the registry reader with `registry_duplicate_model_id`
- **AND** no forecast, forcing, SHUD, parse, or publish stage is submitted for the ambiguous model.

### Requirement: Fixed SHUD forcing stations are seeded
The system SHALL seed fixed SHUD forcing stations from the processed basin's `qhh.tsd.forc` file into `met.met_station`.

#### Scenario: Forcing stations seeded from qhh.tsd.forc
- **WHEN** QHH bootstrap reads `qhh.tsd.forc`
- **THEN** it creates or updates one active `met.met_station` row per forcing station with `station_role="forcing_grid"`
- **AND** each row includes SHUD forcing index, forcing filename, project name, source file identity, coordinates, and elevation metadata.

#### Scenario: Station count mismatch blocks bootstrap
- **WHEN** the parsed station row count does not match the SHUD forcing file header
- **THEN** bootstrap fails with a station-count blocker
- **AND** it does not mark QHH model readiness as active for scheduling.

#### Scenario: Dynamic forecast values are not preseeded
- **WHEN** bootstrap completes
- **THEN** it has not created `met.forcing_version` or `met.forcing_station_timeseries` rows for future forecast cycles
- **AND** those rows are produced only by per-cycle forcing generation.

### Requirement: QHH output identities are seeded
The system SHALL seed or verify output river/segment identities needed to parse and publish SHUD results.

#### Scenario: Output segment identities available
- **WHEN** QHH bootstrap completes successfully
- **THEN** output parser and publisher can resolve SHUD output river ids to stable river segment identities
- **AND** the identity mapping is linked to the same model/basin version used by forcing generation.

#### Scenario: Missing output mapping blocks parse readiness
- **WHEN** output river/segment identities cannot be resolved
- **THEN** bootstrap or preflight records a parse-readiness blocker
- **AND** SHUD output is not reported as display-ready.
