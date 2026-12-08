## ADDED Requirements

### Requirement: The ERA5 CDS client SHALL be built with its transfer progress bar turned off

When the ERA5 adapter builds the CDS API client itself, it SHALL ask for no progress bar, so that a transfer writes no progress line — whose description can be the result URL's file name with its query — to stderr. A client object handed to the adapter SHALL be used as given.

#### Scenario: Adapter builds the client

- **GIVEN** the CDS backend and no client object supplied
- **WHEN** the adapter builds the CDS API client
- **THEN** the client is constructed with the progress bar turned off

#### Scenario: Client supplied

- **GIVEN** a client object supplied by the caller
- **WHEN** the adapter wraps it
- **THEN** the CDS API module is not imported and the object is used unchanged
