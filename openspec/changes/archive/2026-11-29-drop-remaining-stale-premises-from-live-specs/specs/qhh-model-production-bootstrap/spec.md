## MODIFIED Requirements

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

#### Scenario: No active model is explicit blocker
- **WHEN** the registry manifest holds no active model row, QHH included
- **THEN** scheduler evidence reports `active_model_count=0` and `counts.selected_model_count=0`, with no candidate and no blocked candidate; the pass is not blocked on that account, because a registry with no active row is still `ready`, not `blocked`
- **AND** `list-operator-actions` classifies that pass with reason `no_models_evaluated`, which is where an empty registry becomes visible to the operator
- **AND** the pass evidence carries `production_ready: false`, as the evidence of every pass does.

#### Scenario: Duplicate active model rejected
- **WHEN** two active rows of the registry manifest share a `model_package_uri` or a package checksum
- **THEN** scheduler discovery excludes each of those rows with reason `duplicate_active_model_identity`, and a manifest that repeats a `model_id` is refused by the registry reader with `registry_duplicate_model_id`
- **AND** no forecast, forcing, SHUD, parse, or publish stage is submitted for the ambiguous model.
