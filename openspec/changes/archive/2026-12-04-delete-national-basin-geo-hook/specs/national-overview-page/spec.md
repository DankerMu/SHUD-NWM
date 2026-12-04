## MODIFIED Requirements

### Requirement: Overview map displays national basin context

The system SHALL display the national extent with hydrologic risk layers where data is available. The national map SHALL NOT draw basin boundaries or the basin name labels that hang on them (owner ruling 2026-11-30), and with no basin drawn there is no basin to click. The page SHALL NOT request a static national geometry file: nothing on it reads one, and the national river layer comes from vector tiles.

#### Scenario: National map initializes at China extent
- **WHEN** the overview map loads
- **THEN** it MUST initialize to a national China extent matching approximately 73E-135E and 18N-53N
- **AND** it MUST NOT draw basin boundaries or basin name labels, whether or not boundary data is available

#### Scenario: National hydrologic risk layer renders
- **WHEN** river network or discharge data is available for the active layer/source/time
- **THEN** the overview map MUST render the national river or risk layer using the active hydrologic color scale
- **AND** unavailable river/risk data MUST show a scoped unavailable state rather than fake geometry or values

#### Scenario: The page requests no static national geometry
- **WHEN** the overview page loads and settles
- **THEN** it has made no request under `/geo/`

