# frontend-navigation-state Specification

## Purpose
Define the frontend's navigation entries and the URL query contract that restores shareable overview state: source,
cycle, valid time, hydrology layer, basemap and the station-overlay flag, with invalid values corrected to defaults
and the retired `basinId` key dropped. Require operator context to carry over from the overview to monitoring, and
tests that cover routes, query parsing and serialization.

## Requirements

### Requirement: Global navigation matches product workflow

The system SHALL update frontend navigation to expose the product workflow defined by the GIS design while preserving implemented pages.

#### Scenario: Navigation contains implemented workflow entries
- **WHEN** the app shell renders
- **THEN** navigation MUST include 全国总览, 水文预报, and 产品监控 entries
- **AND** entries for unimplemented larger pages such as 气象数据 or 系统管理 MUST be either hidden, disabled, or linked to an explicit placeholder according to the implementation decision

#### Scenario: Existing implemented pages remain accessible
- **WHEN** an operator navigates to existing forecast or monitoring workflows
- **THEN** those pages MUST remain reachable after the overview route migration
- **AND** their tests MUST be updated or preserved to assert the new route locations

### Requirement: URL query restores shareable state

The system SHALL encode shareable overview state in URL query parameters. Basin-detail state is retired (#2109 decision B); `basinId` is not a query key. `segmentId` is not a query key either (#3495 A1): the river curve window opens only from a map click.
The active hydrology product layer SHALL be encoded separately from the meteorological-station overlay. Station overlay visibility SHALL be encoded as `metStations=1` when enabled and omitted when disabled. Stale `layer=met-stations` URLs SHALL be accepted as a legacy alias and normalized to a valid hydrology layer plus `metStations=1`.

#### Scenario: Overview query is restored
- **WHEN** an operator opens an overview URL containing valid `source`, `cycle`, `validTime`, `layer`, or `basemap` state
- **THEN** the overview page MUST initialize controls and map data from those parameters
- **AND** a `metStations=1` parameter MUST initialize the station overlay as enabled
- **AND** a valid hydrology `layer` MUST continue to drive hydrology MVT source selection independently of station overlay visibility

#### Scenario: Invalid query is corrected
- **WHEN** a URL query contains invalid source, layer, basemap, version, or valid-time values
- **THEN** the page MUST fall back to a valid documented default
- **AND** it MUST avoid repeated URL update loops
- **AND** an invalid station-overlay or search value MUST likewise fall back to its documented default (overlay disabled, no search)

#### Scenario: Retired basinId key is dropped
- **WHEN** a URL query contains `basinId`
- **THEN** the page MUST replace the URL with the normalised query without `basinId` and render the national overview

#### Scenario: Retired segmentId key is dropped
- **WHEN** a URL query contains `segmentId`
- **THEN** the page MUST replace the URL with the normalised query without `segmentId` and render the national overview

#### Scenario: Legacy met-stations layer query is normalized
- **WHEN** an operator opens a stale URL whose query contains `layer=met-stations`
- **THEN** the parser MUST treat that URL as station overlay enabled
- **AND** it MUST use `discharge` as the default active hydrology layer unless another valid hydrology layer is explicitly present
- **AND** serialization MUST emit the normalized state without `layer=met-stations`

### Requirement: Cross-page handoff preserves relevant context

The system SHALL preserve relevant operator context when moving between overview, monitoring, and future detail pages.

#### Scenario: Overview links to display coverage
- **WHEN** an operator clicks the display coverage summary from the overview page
- **THEN** the monitoring route MUST receive available source, cycle, run, or valid-time context through URL query where supported

#### Scenario: Overview links to monitoring
- **WHEN** an operator clicks the forecast run summary from the overview page
- **THEN** the monitoring route MUST receive available source/cycle context through URL query where supported

### Requirement: Frontend validation covers the route and state contract

The system SHALL include automated tests that prevent route/state regressions.

#### Scenario: Unit and component route tests run
- **WHEN** frontend unit tests run
- **THEN** they MUST cover route definitions, navigation labels, query parsing, query serialization, and invalid-query fallback behavior
- **AND** they MUST cover that the legacy `/basins/:basinId` redirect and a `?basinId=` query both land on the national overview with no `basinId` key in the final URL (#2109 decision B)

#### Scenario: Playwright route smoke tests run
- **WHEN** frontend end-to-end tests run
- **THEN** they MUST cover `/`, `/overview`, `/forecast` with mocked or fixture data, and existing implemented routes
