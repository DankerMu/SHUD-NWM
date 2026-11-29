## MODIFIED Requirements

### Requirement: Window and mechanism

Retention SHALL use TimescaleDB `drop_chunks` with the default window
`DEFAULT_RETENTION_WINDOW_DAYS` (30 days),
targeting exactly `hydro.river_timeseries` and
`met.forcing_station_timeseries`; chunks are dropped only when their entire
range is older than the window relative to the latest forecast cycle accepted
by the node-27 display catalog. Host wall time is used for receipt/gate
freshness only and SHALL NOT advance the drop cutoff. Metadata and coverage tables (`hydro_run`,
`run_display_coverage`, `forcing_version`, `state_snapshot`, QC/lineage)
SHALL never be retention targets.

#### Scenario: Chunk fully outside the window is dropped

- **WHEN** a chunk's `range_end` is older than the watermark-relative retention window
- **THEN** the chunk MUST be dropped and the receipt MUST record its name and
  freed bytes

#### Scenario: Metadata tables are untouched

- **WHEN** retention enforce completes
- **THEN** row counts of the metadata/coverage tables MUST be unchanged by
  the run

#### Scenario: Display watermark is unavailable

- **WHEN** the runner cannot resolve a latest displayable forecast cycle
- **THEN** it MUST fail closed before chunk enumeration or deletion
