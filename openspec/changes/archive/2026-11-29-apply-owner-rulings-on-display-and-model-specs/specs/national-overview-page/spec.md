## MODIFIED Requirements

### Requirement: Overview map displays national basin context

The system SHALL display the national extent with hydrologic risk layers where data is available. The national map SHALL NOT draw basin boundaries or the basin name labels that hang on them (owner ruling 2026-11-30), and with no basin drawn there is no basin to click.

#### Scenario: National map initializes at China extent
- **WHEN** the overview map loads
- **THEN** it MUST initialize to a national China extent matching approximately 73E-135E and 18N-53N
- **AND** it MUST NOT draw basin boundaries or basin name labels, whether or not boundary data is available

#### Scenario: National hydrologic risk layer renders
- **WHEN** river network or discharge data is available for the active layer/source/time
- **THEN** the overview map MUST render the national river or risk layer using the active hydrologic color scale
- **AND** unavailable river/risk data MUST show a scoped unavailable state rather than fake geometry or values

#### Scenario: Basin click fits the camera and stays on the overview
- **WHEN** an operator clicks a visible basin on the overview map
- **THEN** the map camera MUST fit that basin's bounding box
- **AND** the page MUST stay on the national overview: no basin drill-down mode, no route change, and no `basinId` written to the URL
- **AND** every other basin MUST remain rendered and clickable
