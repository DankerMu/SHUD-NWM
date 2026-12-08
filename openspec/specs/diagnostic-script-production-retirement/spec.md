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
