## ADDED Requirements

### Requirement: A download command that cannot be started SHALL fail its source and not the pass

When the node-27 download runner cannot start a source's download command — the program is missing or not executable, or the operating system refuses to create the process — the runner SHALL record that source as failed with a return code and an error code of its own, distinct from a timeout and from an unavailable temporary directory, SHALL go on to the remaining sources of the pass, and SHALL write the pass summary as for any failed source. The source's temporary directory SHALL be prepared before and emptied after the attempt, as for a command that started. The text of the operating-system error SHALL appear in the source's detail bounded and redacted.

#### Scenario: Command that cannot be started for one source of two

- **GIVEN** a pass over two sources where the first source's download command cannot be started
- **WHEN** the pass runs
- **THEN** the first source's detail is failed with the not-started error code, its temporary directory is empty afterwards, the second source's command runs, the summary file is written by this pass, and the pass ends with the completed-with-failures status
