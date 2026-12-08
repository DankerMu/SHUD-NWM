# node27-download-orchestration Specification

## Purpose
Define how the node-27 download job acquires GFS and IFS source cycles and hands them to the scheduler through raw
manifests on the shared object store: which cycles a pass may take, how it chooses one when none is given, and what
a finished cycle looks like to its consumer.

## Requirements

### Requirement: Node-27 download runner owns source acquisition handoff

The system SHALL run production GFS/IFS source discovery and raw download on
node-27 under an explicit data-plane download role, separate from the node-27
display_readonly runtime, and SHALL persist raw files plus manifest evidence on
the shared NFS object-store.

#### Scenario: Download preflight validates node-27 writer dependencies

- **WHEN** the node-27 download runner starts
- **THEN** it validates writer `DATABASE_URL`, `OBJECT_STORE_ROOT`,
  `WORKSPACE_ROOT`, GRIB toolchain availability, source cycle-hour config,
  bbox config, lock path, and log/evidence roots before downloading
- **AND** it rejects display_readonly-like credentials and historical PostgreSQL
  endpoints of the retired node-22 host such as `:55433`
- **AND** failure output redacts credentials and exits before partial DB or
  object-store mutation.

#### Scenario: Download evidence is bounded and credential-safe

- **WHEN** a node-27 download pass completes or fails
- **THEN** it writes a bounded JSON summary that identifies source, cycle,
  status, manifest URI, file count, bytes written, retry count, object-store
  root identity, and database host/port without secrets
- **AND** one source failure does not imply display API failure or readonly
  runtime misconfiguration.

#### Scenario: Node-27 raw cycle state is canonical

- **WHEN** a GFS or IFS source cycle is downloaded in production
- **THEN** raw source-cycle state and manifest identity are written to node-27
  active PostgreSQL
- **AND** the historical PostgreSQL of the retired node-22 host is not read or
  written for source-cycle truth
- **AND** re-running the same cycle is idempotent and does not corrupt existing
  raw manifest identity.

#### Scenario: NFS raw manifest handoff is complete before node-22 scheduling

- **WHEN** a node-27 download completes for a GFS or IFS cycle
- **THEN** the raw manifest exists at the shared NFS object-store path
  corresponding to `raw/<source>/<cycle>/manifest.json`
- **AND** every referenced local raw file exists, is regular, and is non-empty
- **AND** the manifest source, cycle, and URI suffix match the cycle that
  the compute role's scheduler will evaluate.

### Requirement: Node-27 production pass drives allowed cycles

The system SHALL provide a bounded production pass that selects allowed GFS/IFS
business cycles on node-27 and hands completed raw cycles to the compute role's scheduler
through the shared NFS manifest contract.

#### Scenario: Allowed-cycle selection remains explicit

- **WHEN** the production download pass selects candidate source cycles
- **THEN** it honors the configured allowed UTC cycle hours
- **AND** it records skipped, unavailable, already-complete, failed, and
  downloaded cycles separately for GFS and IFS.

#### Scenario: Public display advances from node-27-downloaded raw cycles

- **WHEN** a new production GFS or IFS cycle is downloaded by node-27
- **THEN** the compute role's scheduler observes the raw manifest on NFS before starting
  downstream compute
- **AND** subsequent compute/ingest/display evidence uses the same
  source/cycle/run identity
- **AND** public latest-product endpoints can advance without the compute role performing
  a production download for that cycle.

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

### Requirement: Each source is downloaded by its own pass under its own delay
The node-27 download job SHALL run one pass per source on the production timer, SHALL exclude concurrent passes per source and not across sources, and SHALL resolve the automatic-selection delay per source: `NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_<SOURCE>` when set, otherwise the shared `NODE27_DOWNLOAD_CYCLE_DELAY_HOURS`, otherwise 8 hours. A pass that selects several sources SHALL use the largest delay among them and SHALL hold the lock of every one of them.

#### Scenario: A source's own delay decides its latest allowed cycle
- **WHEN** the GFS delay key is 6, the shared key is 8, and the time is 6 hours and one minute after a cycle
- **THEN** a pass for GFS alone treats that cycle as its latest allowed cycle
- **AND** a pass for IFS alone treats the previous cycle as its latest allowed cycle

#### Scenario: One source's gap does not pin the other source
- **WHEN** an older cycle is not ready for IFS only and the newest cycle allowed for GFS is not yet downloaded
- **THEN** the GFS pass selects that newest cycle
- **AND** the IFS pass selects the older cycle

#### Scenario: A pass with several sources uses the largest delay
- **WHEN** a pass runs for GFS and IFS together with a GFS delay of 6 and a shared delay of 8
- **THEN** its latest allowed cycle is the one the 8 hour delay allows

#### Scenario: An invalid per-source delay stops selection
- **WHEN** the delay key of a selected source is not numeric or is outside 0..72
- **THEN** automatic selection fails the same way it does for an invalid shared key, naming the per-source key
- **AND** an invalid delay key of a source the pass did not select is ignored

#### Scenario: Passes for different sources do not block each other
- **WHEN** a GFS pass holds its lock
- **THEN** an IFS pass configured with the same lock path runs its download
- **AND** a second GFS pass ends as lock-blocked without downloading

#### Scenario: A pass with several sources is excluded by any of them
- **WHEN** a pass selects GFS and IFS and the lock of one of them is held
- **THEN** it ends as lock-blocked without downloading
- **AND** it leaves the lock of the other source free

#### Scenario: The wrapper runs one source when given one
- **WHEN** the download wrapper is started with the argument `GFS`
- **THEN** the runner is started with `--source GFS`
- **AND** the log file and the summary file are the configured ones with `-gfs` before the extension

#### Scenario: The wrapper refuses an unknown source
- **WHEN** the download wrapper is started with an argument that is not a supported source, or with more than one argument
- **THEN** it exits with the blocked return code and does not start the runner

#### Scenario: The wrapper without an argument is unchanged
- **WHEN** the download wrapper is started without an argument and no per-source delay key is set
- **THEN** the runner is started without `--source` and with the configured log and summary paths
- **AND** the pass selects the same cycle, for the same sources, as before this requirement

#### Scenario: The shipped units run one instance per source
- **WHEN** the download units in the repository are read
- **THEN** there is a template service that starts the wrapper with the instance name and a template timer that starts the same instance every 30 minutes
- **AND** there is no download unit that runs both sources

### Requirement: Each download command runs with a temporary directory of its own that the runner empties

The node-27 download runner SHALL, while it holds the source's lock and before it starts that source's download command, prepare a temporary directory for that source below the workspace root, remove everything in it without following symbolic links, and hand it to the command as its temporary directory. It SHALL empty the directory again when the command has ended, however it ended. When the directory cannot be prepared safely the runner SHALL NOT start the command and SHALL record that source as failed with a stable error code; a source recorded so counts as a failure of the pass even when the pass started no command. Directories of different sources SHALL be distinct, and the runner SHALL NOT create or empty a directory for a source it skips as ready, nor in a pass that is lock-blocked, blocked in preflight, or run as a preflight only.

#### Scenario: Residue of a killed command

- **GIVEN** a file left in the source's temporary directory by an earlier command that was killed
- **WHEN** the next pass for that source starts its command
- **THEN** the file is gone before the command starts, and the command's temporary directory is that directory

#### Scenario: Command times out

- **GIVEN** a download command that writes a temporary file and exceeds the command timeout
- **WHEN** the pass ends
- **THEN** the source is recorded with the timeout error code as before, and its temporary directory is empty

#### Scenario: A source's directory cannot be prepared safely

- **GIVEN** one source's temporary directory is a symbolic link
- **WHEN** the pass reaches that source
- **THEN** its command is not started, the source is recorded as failed with the temporary-directory error code, nothing behind the link is removed, and the other sources of the pass still run

#### Scenario: The shared parent cannot be used safely

- **GIVEN** the parent of the sources' temporary directories below the workspace root is a symbolic link or not a directory
- **WHEN** the pass runs
- **THEN** no command is started, every source is recorded as failed with the temporary-directory error code, nothing behind the link is removed, and the pass ends with a non-zero return code

#### Scenario: Command not started

- **GIVEN** a pass that cannot take the lock, is blocked in preflight, or finds the source's cycle already ready
- **WHEN** the pass ends
- **THEN** that source's temporary directory was neither created nor emptied

### Requirement: A download command that cannot be started SHALL fail its source and not the pass

When the node-27 download runner cannot start a source's download command — the program is missing or not executable, or the operating system refuses to create the process — the runner SHALL record that source as failed with a return code and an error code of its own, distinct from a timeout and from an unavailable temporary directory, SHALL go on to the remaining sources of the pass, and SHALL write the pass summary as for any failed source. The source's temporary directory SHALL be prepared before and emptied after the attempt, as for a command that started. The text of the operating-system error SHALL appear in the source's detail bounded and redacted.

#### Scenario: Command that cannot be started for one source of two

- **GIVEN** a pass over two sources where the first source's download command cannot be started
- **WHEN** the pass runs
- **THEN** the first source's detail is failed with the not-started error code, its temporary directory is empty afterwards, the second source's command runs, the summary file is written by this pass, and the pass ends with the completed-with-failures status
