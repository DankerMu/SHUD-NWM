## MODIFIED Requirements

### Requirement: Frontend precipitation overlay follows the hydrology selection
The frontend SHALL render the precipitation PNG as a MapLibre `image` source + `raster` layer (opacity 0.55, linear resampling) placed beneath the national river layers, driven by the same `(source, cycle, validTime)` as the discharge layer. The overlay SHALL be a boolean query-state field `precip` defaulting to `true`, serialized as `precip=0` when disabled, and MUST NOT be a member of the `M11Layer` union. The overlay URL MUST only ever name `gfs` or `ifs`, the only source values the query state can hold (`map-layer-timeline-controls`, "Source selection drives layer data").

#### Scenario: Overlay tracks timeline
- **WHEN** the operator changes `validTime`, `cycle`, or `source`
- **THEN** the image source URL updates to `/api/v1/precip/{source}/{cycle}/{validTime}.png` for the new selection, with `cycle` and `validTime` in the seconds-precision RFC3339 spelling

#### Scenario: Non-concrete source resolves or hides
- **WHEN** the active source is `best` or `compare` (restored from a shared URL)
- **THEN** the overlay URL uses the concrete GFS or IFS source that Best Available resolved to
- **AND** when no concrete source can be resolved (including `compare`, which has no single source), the raster layer is hidden with a stated reason and no precipitation request is issued
- **AND** the string `/api/v1/precip/best/` or `/api/v1/precip/compare/` MUST NOT appear in any issued request

#### Scenario: Incomplete window is hidden honestly
- **WHEN** the current `validTime` is not in the precip index `valid_times[]`
- **THEN** the raster layer is hidden
- **AND** a notice near the timeline states that the 24h precipitation window is incomplete for this time

#### Scenario: Unmirrored cycle is distinguishable from an incomplete window
- **WHEN** the index request for the selected `(source, cycle)` returns HTTP 404 with code `PRECIP_CYCLE_NOT_MIRRORED` (a cycle the discharge cycles endpoint still lists but whose precipitation mirror is absent or pruned)
- **THEN** the raster layer is hidden and the discharge layer and timeline keep working
- **AND** the notice states that this cycle has no precipitation mirror, with wording distinct from the incomplete-window notice, so the two states are told apart in the UI and in the vitest assertion
- **AND** no PNG request is issued for that cycle

#### Scenario: URL round-trip
- **WHEN** the URL contains `precip=0`
- **THEN** the parsed state has `precip === false` and the overlay is not registered
- **AND** serializing a state with `precip === true` omits the parameter

#### Scenario: Legend shows both layers
- **WHEN** the precipitation overlay is enabled
- **THEN** the legend panel shows the six-class precipitation legend (mm/24h) beneath the discharge legend
- **AND** the panel renders its swatch colours and thresholds from the precip index `legend[]` (or the `/api/v1/layers` `precip` entry), never from a hardcoded frontend palette, so the six hex values cannot drift between PNG and legend
