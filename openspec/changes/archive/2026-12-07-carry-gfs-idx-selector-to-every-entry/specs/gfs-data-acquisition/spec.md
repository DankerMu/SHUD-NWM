## ADDED Requirements

### Requirement: The GFS manifest SHALL carry each variable's selected index record on that variable's entry

When a GFS file is fetched from a cloud mirror, the adapter selects one index record per variable. The stored manifest SHALL carry that selection on every manifest entry of the file, for the entry's own variable, under `idx_selector` (the step range, and for precipitation whether the record is the accumulation since the cycle start or a single interval bucket); the per-file map `idx_selectors` SHALL remain on the file's first entry. For a file fetched from a cloud mirror, a consumer that converts one variable SHALL be able to read that variable's selection from that variable's entry alone.

This SHALL hold however many passes a cycle takes: entries of files kept from an interrupted pass, and entries of files left in place when a completed cycle fetches another file again, SHALL keep the selections recorded when those files were fetched, as far as the stored manifest or progress record still holds them. A selection SHALL NOT be carried over to a file that is fetched again, from a manifest stored under a different source policy, or from an untrusted progress record. A file delivered by NOMADS, which selects on the server, has no selection. Selections SHALL NOT enter `source_policy`, `source_object_identity` or any identity digest, and recording them SHALL NOT cause a manifest write on a completed cycle that has nothing to fetch.

#### Scenario: Every entry of a fetched file carries its own selection

- **WHEN** a file with several variables is fetched from a cloud mirror
- **THEN** each of its manifest entries carries the index record selected for that entry's variable, and the first entry also carries the map of all of them

#### Scenario: Precipitation published only as an interval bucket

- **GIVEN** a forecast hour whose index has no accumulation-since-cycle-start record for precipitation, only one interval bucket
- **WHEN** the cycle is downloaded and its precipitation is converted
- **THEN** the precipitation entry of that hour says `interval_bucket` with the bucket's step range
- **AND** the conversion treats the value as an interval amount and does not subtract the previous hour's accumulation

#### Scenario: Cycle finished over several passes

- **GIVEN** a pass stored some files and was interrupted
- **WHEN** a later pass completes the cycle
- **THEN** the stored manifest is the same as if one pass had downloaded everything, selections on every entry included

#### Scenario: A completed cycle fetches one file again

- **GIVEN** a completed cycle with one raw file missing from the store
- **WHEN** the download fetches that file again
- **THEN** the entries of the other files keep their selections, and the entries of the fetched file carry the selection made by this fetch

#### Scenario: Selections are not inherited across a source policy change

- **GIVEN** a completed cycle whose stored manifest was written under a different source policy
- **WHEN** the download runs again
- **THEN** no selection is taken from the stored manifest

#### Scenario: A completed cycle with nothing to fetch

- **WHEN** the download runs again on a completed cycle whose files are all in place
- **THEN** the stored manifest is not rewritten
