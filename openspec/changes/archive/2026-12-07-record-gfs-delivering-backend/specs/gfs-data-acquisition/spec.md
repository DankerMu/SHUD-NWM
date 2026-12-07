## ADDED Requirements

### Requirement: GFS download SHALL record the backend that delivered each file

For every file a GFS download pass fetches, the adapter SHALL record the name of the backend that delivered it (`s3`, `gcs`, `azure`, `ftpprd` or `nomads`), the SHA256 of the stored bytes and their size in `delivery.json` in the cycle's raw directory (`raw/gfs/{compact_cycle}/delivery.json`), one record per storage key. The file SHALL be kept after the cycle completes and SHALL be merged across passes, not rewritten: a file this pass did not fetch keeps the record it had. A record holds the configured backend name only; it SHALL NOT contain a mirror base URL, a resolved URL, a query string or any credential.

`delivery.json` SHALL NOT take part in any trust, readiness or verification decision and SHALL NOT enter the manifest, `source_policy` or `source_object_identity`: with the same configuration and the same bytes on disk, the manifest, its digests and the decision to trust a stored cycle SHALL be the same whether `delivery.json` exists, is missing or is damaged. A failure to read or write `delivery.json` SHALL be logged as a warning (at most one about reading and one about writing per pass) and SHALL NOT change any file's download result, the cycle status or the retry count, and SHALL NOT delete a stored file; a `delivery.json` the object store cannot read SHALL NOT be overwritten. Recording SHALL NOT depend on the download progress file: a completed cycle that fetches a missing file again is recorded too.

A record whose SHA256 differs from the file on disk is stale, and a reader SHALL ignore it. The download command's success output SHALL carry the number of files fetched in this pass per backend, counted by file and not by manifest entry.

#### Scenario: A later backend delivers the file

- **GIVEN** the backends ahead in the configured order do not deliver a file (a 404 or no index record, a network error, a rate limit, a cooldown or an open circuit breaker)
- **WHEN** a later backend delivers it
- **THEN** the file's record in `delivery.json` names the backend that delivered it, with the SHA256 and size of the stored bytes

#### Scenario: The record is kept when the cycle completes

- **WHEN** every file of a cycle has been downloaded
- **THEN** the progress file is removed and `delivery.json` stays, with one record per file this system downloaded

#### Scenario: A resumed pass keeps the earlier records

- **GIVEN** an earlier pass stored some files and was interrupted, and `delivery.json` holds their records
- **WHEN** the next pass fetches only the remaining files
- **THEN** the earlier records are unchanged and each newly fetched file gains a record

#### Scenario: Manifest, digests and trust do not depend on the record

- **GIVEN** a completed cycle with unchanged raw files
- **WHEN** `delivery.json` is present, removed, or replaced by unreadable content, and the download is run again
- **THEN** no file is fetched, the cycle stays `raw_complete`, and `manifest.json`, `source_policy` and `source_object_identity` are the same in all three cases

#### Scenario: Writing the record fails

- **WHEN** writing `delivery.json` fails
- **THEN** one warning is logged and the pass records no further deliveries
- **AND** every file is downloaded as usual, the cycle reaches `raw_complete`, and no stored file is deleted

#### Scenario: An existing delivery.json cannot be read

- **WHEN** the object store fails while reading an existing `delivery.json`
- **THEN** one warning is logged, the pass does not write `delivery.json`, and the existing file is not overwritten

#### Scenario: The download command reports files per backend

- **WHEN** a download command ends successfully
- **THEN** its JSON output carries the number of files each backend delivered in this pass, and an empty object when nothing was fetched

#### Scenario: A completed cycle fetches one file again

- **GIVEN** a `raw_complete` cycle with one raw file missing from the store
- **WHEN** the download command fetches that file again
- **THEN** its record in `delivery.json` is replaced by the backend that delivered it now, and the other files' records are unchanged
