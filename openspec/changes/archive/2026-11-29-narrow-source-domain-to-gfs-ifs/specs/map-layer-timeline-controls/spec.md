## MODIFIED Requirements

### Requirement: Source selection drives layer data

The system SHALL support explicit GFS/IFS source selection for the national overview. `gfs` and `ifs` are the only source values. The basin-detail source/scenario choices (Best Available, GFS + IFS 对比) are retired with the basin-detail lane (#2109 decision B), and so are their URL values `best` and `compare` (#3495).

#### Scenario: Source selector renders required choices
- **WHEN** the national overview controls render
- **THEN** the operator MUST be able to select GFS or IFS via a segmented control in the bottom control bar, defaulting to GFS
- **AND** Best Available and GFS + IFS 对比 MUST NOT be offered at national scale

#### Scenario: Source changes data requests and URL state
- **WHEN** the operator changes source/scenario
- **THEN** map layers, precipitation overlay, summaries, cycle list, and timeline valid times MUST refresh for the selected source/scenario
- **AND** an open river curve window is not refreshed by the source change: it loads both GFS and IFS for its segment whatever the source selector says (`map-feature-popups`, "点击河段要素弹出按源独立加载的 q_down 预报曲线窗")
- **AND** the URL query MUST preserve the selected source/scenario where shareable

#### Scenario: Retired and unknown source values fall back to GFS
- **WHEN** a URL carries `source=best`, `source=compare` or any other value that is not `gfs` or `ifs` after trimming and lower-casing
- **THEN** the page MUST behave as for `source=gfs`: the source control shows GFS selected, every source-scoped overview request (runs, pipeline status, discharge cycles and valid times, national MVT tiles, precipitation index and PNG) uses the GFS source, and no request names `best` or `compare`
- **AND** the page MUST replace the URL with the normalised query, which omits the default source
- **AND** once the URL has been replaced it MUST NOT show an error or an empty page

#### Scenario: Best Available is retired
- **WHEN** historical evidence or a pre-V2.0 change mentions Best Available provenance display
- **THEN** the current national overview does not offer Best Available and has no provenance surface for it; the scenario is kept as retired context (basin-detail lane retired, #2109 decision B)

#### Scenario: GFS and IFS comparison is retired
- **WHEN** historical evidence or a pre-V2.0 change mentions the GFS + IFS 对比 segment comparison
- **THEN** the current national overview does not offer GFS + IFS 对比; the scenario is kept as retired context (basin-detail lane retired, #2109 decision B)
