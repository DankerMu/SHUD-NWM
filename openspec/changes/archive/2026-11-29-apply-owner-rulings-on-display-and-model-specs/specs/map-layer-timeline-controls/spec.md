## RENAMED Requirements

- FROM: `### Requirement: Layer controls cover hydrology, meteorology, and base groups`
- TO: `### Requirement: Layer controls cover hydrology and meteorology groups`

## MODIFIED Requirements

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
