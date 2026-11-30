## MODIFIED Requirements

### Requirement: Notices and status overlays do not collide with mobile chrome

In mobile form every floating map notice (station status, overview loading, empty data, data anomaly, precipitation) and every map status overlay (map unavailable, selected segment unavailable, map source error) SHALL be placed inside the map region where it does not intersect the launcher column, the bottom control bar or another notice or status overlay, and its text SHALL occupy at most two lines, truncating beyond that. A notice or status overlay is not required to avoid an expanded overlay panel or an open curve sheet, either of which may cover it.

#### Scenario: Station notice

- **WHEN** the station overlay is on and its status notice is shown at 390×664
- **THEN** the notice's bounding box lies inside the map region, does not intersect any launcher or the control bar, and is at most two text lines high

#### Scenario: Loading notice

- **WHEN** the overview-loading notice is shown at 390×664 or 750×342
- **THEN** the notice's bounding box lies inside the map region and does not intersect any launcher or the control bar

#### Scenario: Status overlay alone

- **WHEN** the map-source-error status overlay is shown at 390×664 or 750×342
- **THEN** its bounding box lies inside the map region, does not intersect any launcher or the control bar, and is at most two text lines high

#### Scenario: Notice with a status overlay

- **WHEN** a floating notice and the map-source-error status overlay are shown together at 390×664
- **THEN** their bounding boxes do not intersect each other
