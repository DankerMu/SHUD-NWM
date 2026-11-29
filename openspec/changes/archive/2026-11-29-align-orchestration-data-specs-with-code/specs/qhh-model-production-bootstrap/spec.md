## MODIFIED Requirements

### Requirement: Active QHH model instance
The scheduler SHALL discover QHH only through an active production model instance published in the scheduler's model registry. The production scheduler of the compute role reads that registry from the DB-free file registry manifest named by `NHMS_SCHEDULER_REGISTRY_MANIFEST`, not from a database.

#### Scenario: Active model contains scheduler-required fields
- **WHEN** QHH bootstrap creates or verifies the active `core.model_instance`
- **THEN** the record exposes scheduler-required `model_id`, `basin_id`, `basin_version_id`, `river_network_version_id`, `model_package_uri`, and `shud_code_version`
- **AND** its `resource_profile` marks the model runnable and includes the minimum QHH runtime/display metadata needed by production planning.

#### Scenario: Active model candidate exists
- **WHEN** QHH bootstrap has created or activated the model instance
- **THEN** production scheduler candidate discovery can resolve model id, basin version, river network version, package URI/root, SHUD project name, and resource profile
- **AND** the candidate identity is stable across repeated scheduler scans.

#### Scenario: Plan production discovers bootstrapped QHH
- **WHEN** `nhms-pipeline plan-production --model-id <qhh_model_id>` runs after bootstrap
- **THEN** candidate evidence includes the QHH model
- **AND** the model is not excluded with `not_shud_model`, `not_runnable`, or `incomplete_model_metadata`.

#### Scenario: No active model is explicit blocker
- **WHEN** no active QHH model instance exists
- **THEN** scheduler evidence reports `active_model_count=0` and a no-candidate blocker
- **AND** the scheduler does not report the pass as production-ready.

#### Scenario: Duplicate active model rejected
- **WHEN** more than one active QHH model instance matches the same basin/project identity
- **THEN** scheduler discovery fails with a duplicate-active-model blocker
- **AND** no forecast, forcing, SHUD, parse, or publish stage is submitted for the ambiguous model.
