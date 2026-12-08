## ADDED Requirements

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
