# meteorology-grid-layer-contract Specification

## Purpose
Define the renderer-neutral metadata contract for meteorology grid products: variables, sources, valid times, units,
resolutions, bounding box, tile and query URL templates, comparison support and restricted or unavailable reasons. The
grid page drives tiles, queries, area statistics and the timeline from this contract alone, and disables or validates
instead of fabricating values when a product is restricted, empty or out of bounds.
## Requirements
### Requirement: Meteorology grid metadata contract
The system SHALL provide renderer-neutral metadata for variables PRCP/TEMP/RH/wind/Rn/Press, sources GFS/IFS/ERA5/CLDAS/Best Available, valid times, units, native time resolution, spatial resolution, bbox, tile URL templates, grid-cell query URLs, area-stat query URLs, comparison support, and restricted/unavailable reasons.

#### Scenario: Valid metadata
WHEN a variable/source has valid times
THEN the grid page can request tiles, query endpoints, area statistics, and timeline ticks without generated hour or value sequences

#### Scenario: Restricted source
WHEN CLDAS is configured as restricted
THEN metadata includes restricted reason and UI disables playback/query for CLDAS

#### Scenario: Empty valid times
WHEN a variable/source has no contract-provided valid times
THEN metadata marks the product unavailable and the UI disables timeline playback, tile rendering, and query controls for that product

#### Scenario: Bounded area statistics
WHEN an area-stat query is inside the advertised bbox and max area contract but the live area-stat service is not connected
THEN the UI renders a scoped unavailable state and does not fabricate a statistic

#### Scenario: Area statistics validation
WHEN an area-stat query exceeds the advertised bbox, resolution, or max area contract
THEN the UI renders a validation state instead of an unbounded raster read or fabricated statistic

