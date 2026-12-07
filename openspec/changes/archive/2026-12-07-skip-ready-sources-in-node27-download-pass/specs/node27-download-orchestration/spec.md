## MODIFIED Requirements

### Requirement: Automatic cycle selection re-drives incomplete cycles and serves the latest allowed cycle first
When no explicit cycle time is given, the node-27 download pass SHALL judge a cycle as downloaded for a source only when the raw manifest readiness rule the scheduler applies answers `ready` for that source and cycle: the manifest identity matches and every referenced raw file is a non-empty regular file. A cycle is ready when every selected source is ready for it; a cycle with at least one selected source that is not ready is a not-ready cycle. Over the window from the chain start to the latest allowed cycle, the pass SHALL select the latest allowed cycle when it is a not-ready cycle, otherwise the oldest not-ready cycle, otherwise the latest allowed cycle. The pass summary SHALL list the cycles judged not ready with the status and reason per source, bounded in length.

With automatic selection the pass SHALL NOT start the download command of a source that this judgement, made in the same pass, found `ready` for the selected cycle. It SHALL record that source in the summary as `skipped_ready`, counted apart from the sources whose command ran, and a pass that starts no command SHALL complete with return code 0. A source whose readiness for the selected cycle was not judged in the pass — no raw seed in the window, a selected cycle outside the judged window — and a source judged anything other than `ready` SHALL have its command started. A pass that cannot take the lock of every selected source SHALL end lock-blocked whether or not its sources would have been skipped.

An explicit cycle time SHALL be honoured as before: the command of every selected source SHALL be started whatever the readiness of that cycle.

#### Scenario: Started-but-incomplete older cycle is selected again
- **GIVEN** three consecutive allowed cycles whose manifests and files are complete for GFS and IFS
- **AND** one raw file of the middle cycle is then removed for IFS
- **WHEN** the newest of the three is the latest allowed cycle and the pass selects automatically
- **THEN** the middle cycle is selected

#### Scenario: Latest allowed cycle is served before older gaps
- **GIVEN** an older cycle that is not ready and a latest allowed cycle that is not ready
- **WHEN** the pass selects automatically
- **THEN** the latest allowed cycle is selected

#### Scenario: Oldest not-ready cycle is served once the latest is ready
- **GIVEN** a ready latest allowed cycle and two older cycles that are not ready
- **WHEN** the pass selects automatically
- **THEN** the older of the two is selected

#### Scenario: A cycle that never gets a manifest does not starve the latest
- **GIVEN** an older cycle with no manifest for one selected source and a latest allowed cycle with no manifest
- **WHEN** the pass selects automatically
- **THEN** the latest allowed cycle is selected

#### Scenario: Complete chain
- **GIVEN** every cycle from the chain start to the latest allowed cycle is ready
- **WHEN** the pass selects automatically
- **THEN** the latest allowed cycle is selected and the summary lists no not-ready cycle
- **AND** no download command is started
- **AND** the pass completes with return code 0 and its summary records every selected source as `skipped_ready`

#### Scenario: Not-ready cycles are reported
- **GIVEN** an older cycle that is not ready for one source
- **WHEN** the pass or the preflight-only run completes with automatic selection
- **THEN** its summary names that cycle with the source's readiness status and reason

#### Scenario: Selected cycle is ready for one of two sources
- **GIVEN** a pass that selects GFS and IFS, and a selected cycle that is ready for GFS and not ready for IFS
- **WHEN** the pass runs with automatic selection
- **THEN** only the IFS download command is started
- **AND** the summary records GFS as `skipped_ready` and counts one command

#### Scenario: First pass on a store with no raw seed
- **GIVEN** an object store with no raw manifest in the lookback window
- **WHEN** the pass runs with automatic selection
- **THEN** the latest allowed cycle is selected and the download command of every selected source is started

#### Scenario: Explicit cycle time re-runs a ready cycle
- **GIVEN** a cycle that is ready for every selected source
- **WHEN** the pass runs with that cycle given explicitly
- **THEN** the download command of every selected source is started and no source is recorded as `skipped_ready`
