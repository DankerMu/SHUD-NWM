## ADDED Requirements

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
