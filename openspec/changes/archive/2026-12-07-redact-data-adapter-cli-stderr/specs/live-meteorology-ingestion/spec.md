## ADDED Requirements

### Requirement: Data-adapter download commands SHALL redact what they write to stderr

The `nhms-gfs`, `nhms-ifs` and `nhms-era5` commands SHALL pass the log records they write to stderr — the message, the exception text with its whole cause chain, and records of third-party libraries that reach the root logger — and the report of an unhandled error through the shared text redaction before the text leaves the process, so that a signed source URL does not appear in what these channels print. An unhandled error SHALL end the command with exit code 1 and SHALL NOT add anything to stdout. Records at WARNING and above SHALL remain visible, with the exception class names and the cause chain readable. The commands SHALL leave the root logger's handlers and level as they found them, however they end.

#### Scenario: Logged exception chain with a signed URL

- **GIVEN** a discovery or download step logs a failure whose cause is an HTTP error naming a URL with a signature in its query
- **WHEN** the command runs
- **THEN** stderr shows the exception classes and the cause chain, and the signature value appears nowhere in it

#### Scenario: Third-party record

- **GIVEN** the download library logs a warning or an error that contains the signed URL
- **WHEN** the command runs
- **THEN** the record is printed without the signature value

#### Scenario: Unhandled error

- **GIVEN** the command body raises an error that is not handled, whose cause names a signed URL
- **WHEN** the command runs
- **THEN** the exit code is 1, stdout has no additional line, and stderr has the traceback without the signature value

#### Scenario: Logging configuration is left as found

- **GIVEN** a process that calls a command entry twice
- **WHEN** each call has ended, by returning or by raising its exit
- **THEN** the root logger has the handlers and the level it had before the call, and each record that reached stderr through the root logger was printed once
