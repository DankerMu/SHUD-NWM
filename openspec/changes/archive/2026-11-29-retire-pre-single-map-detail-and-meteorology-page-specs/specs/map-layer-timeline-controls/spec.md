# map-layer-timeline-controls

## REMOVED Requirements

### Requirement: Source and scenario controls drive layer data

**Reason**: two scenario titles assert the opposite of their bodies ("Best Available exposes provenance", "GFS and IFS comparison is available": both bodies say the choice is not offered), and the source-change scenario lists a comparison availability that no rendered control shows.

**Migration**: replaced by "Source selection drives layer data" below, which keeps the requirement text and the four scenarios, with the two titles corrected and the comparison availability dropped.

## ADDED Requirements

### Requirement: Source selection drives layer data

The system SHALL support explicit GFS/IFS source selection for the national overview. The basin-detail source/scenario choices (Best Available, GFS + IFS 对比) are retired with the basin-detail lane (#2109 decision B).

#### Scenario: Source selector renders required choices
- **WHEN** the national overview controls render
- **THEN** the operator MUST be able to select GFS or IFS via a segmented control in the bottom control bar, defaulting to GFS
- **AND** Best Available and GFS + IFS 对比 MUST NOT be offered at national scale

#### Scenario: Source changes data requests and URL state
- **WHEN** the operator changes source/scenario
- **THEN** map layers, precipitation overlay, summaries, selected segment forecast data, cycle list, and timeline valid times MUST refresh for the selected source/scenario
- **AND** the URL query MUST preserve the selected source/scenario where shareable
- **AND** a restored URL with `source=best` at national scale MUST resolve to `gfs`

#### Scenario: Best Available is retired
- **WHEN** historical evidence or a pre-V2.0 change mentions Best Available provenance display
- **THEN** the current national overview does not offer Best Available and has no provenance surface for it; the scenario is kept as retired context (basin-detail lane retired, #2109 decision B)

#### Scenario: GFS and IFS comparison is retired
- **WHEN** historical evidence or a pre-V2.0 change mentions the GFS + IFS 对比 segment comparison
- **THEN** the current national overview does not offer GFS + IFS 对比; the scenario is kept as retired context (basin-detail lane retired, #2109 decision B)
