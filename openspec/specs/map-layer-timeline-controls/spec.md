# map-layer-timeline-controls Specification

## Purpose
Define the national overview's map controls: grouped hydrology and meteorology layer toggles that mark
unavailable layers honestly, GFS/IFS source selection, basemap switching, a legend matching the active layer, and a
bottom control bar whose cycle selector, timeline and playback operate only over valid times served by the layer API.
With no cycle available the controls render disabled and request no tiles.

## Requirements

### Requirement: Layer controls cover hydrology and meteorology groups

The system SHALL provide grouped layer controls matching the design while honestly representing unavailable layers.

#### Scenario: Layer groups render
- **WHEN** the overview page loads
- **THEN** controls MUST group layers into hydrology and meteorology
- **AND** hydrology controls MUST include river discharge
- **AND** meteorology controls MUST include the past-24h precipitation overlay toggle (default on) and the 气象代站 toggle
- **AND** there is no base-layer group: basin boundaries are not drawn (`national-overview-page`) and the river network has no toggle of its own

#### Scenario: Unimplemented meteorology layers are disabled
- **WHEN** the layer catalog that matches the current query serves no `precip` entry
- **THEN** the precipitation toggle MUST be disabled and marked 未实现
- **AND** the UI MUST not pretend that layer is rendering: a disabled toggle is never shown as pressed
- **AND** while the catalog has not arrived the toggle is disabled without the 未实现 wording (目录未就绪)
- **AND** the control renders no toggle for a temperature grid or any other meteorology grid, and the 气象代站 toggle is never disabled on these grounds
- **AND** the precipitation overlay MUST NOT be listed as unimplemented once the `precip` catalog entry is served

### Requirement: Basemap switching is available

The system SHALL support terrain, satellite, and vector basemap choices for the M11 overview map.

#### Scenario: Basemap changes map style
- **WHEN** an operator selects terrain, satellite, or vector basemap
- **THEN** the map MUST switch to the selected basemap
- **AND** active data layers MUST be restored after a successful basemap switch

### Requirement: Legends reflect active hydrologic layer

The system SHALL show legends that match the active hydrologic display variable.

#### Scenario: Discharge legend is active
- **WHEN** the river discharge layer is active
- **THEN** the legend MUST show discharge units and bins suitable for the selected scale or available data

### Requirement: Timeline is driven by valid times

The system SHALL drive time selection from `/api/v1/layers/discharge/cycles` and `/api/v1/layers/{layer_id}/valid-times?source=&cycle=` as the layer-time contract for the national overview. The bottom control bar SHALL contain a cycle (起报时次) selector, the GFS/IFS segmented control, and the timeline, and SHALL default to the newest cycle at lead 0.

Throughout this capability, "lead 0" names the **first entry of the active cycle's advertised `valid_times[]`**, which equals the cycle instant itself in the fully-covered case. When `mvt-tile-contract` clamps a cycle's list to the intersection coverage window (`max(river_valid_time_start)` after the cycle), the first entry is that clamped instant; the normative selection rule stays "the first entry", and the `+0h … +168h` / 57-entry figures below describe the fully-covered production case rather than constraining the clamped one.

The control bar exists only on the national overview; the basin-detail control bar (run-list cycles, run-metadata valid times) is retired with the basin-detail lane (#2109 decision B).

#### Scenario: Active layer has valid times from layer API
- **WHEN** the national overview loads
- **THEN** the system MUST call `/api/v1/layers/discharge/cycles?source=<source>` (after `mapBootstrapLoading` settles, per `overview-data-contracts`) and MUST consume the default cycle's valid times from `metadata.valid_times`; `/api/v1/layers/discharge/valid-times?source=<source>&cycle=<cycle>` is called only when the selected `(source, cycle)` differs from `(default_source, default_cycle)` (per `frontend-mvt-layer-consumption`)
- **AND** the bottom timeline MUST use the returned `valid_times[]` (3-hour stride, lead +0h … +168h inclusive, 57 entries, matching the canonical f000–f168 product range) for ticks, current-time selection, and next/previous actions
- **AND** ticks MUST be labelled with the lead hour (`+0h`, `+3h`, …) and the valid time
- **AND** the current valid time, source, and cycle MUST be included in map and precipitation requests

#### Scenario: Default position is the cycle start
- **WHEN** the URL carries no `validTime`
- **THEN** the selected valid time MUST be the first entry (lead 0) of the active cycle's list

#### Scenario: Cycle selector is fail-closed
- **WHEN** the cycles endpoint returns an empty list (equivalently, the catalog's `discharge` entry carries `default_cycle: null` and `valid_times: []`)
- **THEN** the cycle selector, timeline, and playback MUST render disabled with a notice that no cycle covers every basin
- **AND** no tiles MUST be requested for a partial cycle, and no request MUST be issued with a literal `{cycle}` segment or a client-invented cycle

#### Scenario: Active layer changes
- **WHEN** an operator switches the active layer, source, or cycle
- **THEN** the timeline MUST switch to the new valid-time list
- **AND** if the previous valid time is not valid for the new list, the system MUST select the first entry (lead 0) without rendering stale map data

#### Scenario: No valid times exist
- **WHEN** no valid times are available for the active layer
- **THEN** the timeline MUST show an empty or disabled state
- **AND** playback controls MUST be disabled

#### Scenario: Timeline renders design metadata
- **WHEN** valid-time metadata includes native time resolution, analysis/forecast boundary, or data-source label
- **THEN** the timeline MUST render ticks according to native time resolution
- **AND** it MUST show the current data-source label
- **AND** it MUST show the Analysis/Forecast divider and current-time marker

#### Scenario: Timeline slider is dragged
- **WHEN** an operator drags the timeline slider to an available valid time
- **THEN** the selected valid time MUST update
- **AND** map layers, precipitation overlay, and summaries that depend on valid time MUST refresh without selecting intermediate invalid times
- **AND** an open river curve window is not refreshed by the drag: its forecast series does not depend on the timeline's valid time

#### Scenario: Floating controls clear the control bar
- **WHEN** the bottom control bar is mounted
- **THEN** the legend and status notices MUST be offset above the bar so nothing overlaps it

#### Scenario: Non-layer detail payload derives valid times
- **WHEN** historical evidence or a pre-V2.0 change mentions a timeline derived from a selected segment forecast payload
- **THEN** the current national overview timeline is driven only by the layer valid-time contract above; the scenario is kept as retired context (basin-detail control bar retired, #2109 decision B)

### Requirement: Playback controls are bounded by valid times

The system SHALL provide previous, play/pause, next, and speed controls that operate only over available valid times.

#### Scenario: Playback advances through valid times
- **WHEN** an operator starts playback
- **THEN** the timeline MUST advance through available valid times in order at the selected speed
- **AND** it MUST stop, loop, or pause at the end according to a documented behavior

#### Scenario: Previous and next respect boundaries
- **WHEN** the current valid time is first or last in the active list
- **THEN** unavailable previous or next actions MUST be disabled or handled without selecting an invalid time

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

