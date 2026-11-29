## MODIFIED Requirements

### Requirement: Basins-backed API surfaces expose model and river data

The system SHALL provide API smoke coverage showing imported Basins models can be listed and inspected through the existing model endpoints, and their river segments can be inspected through the river-segment detail endpoint and drawn from the river-network vector tiles.

#### Scenario: Active model discovery can include Basins model

- **WHEN** an imported Basins model is explicitly activated
- **THEN** model listing and active-model discovery return the Basins `model_id`, `basin_version_id`, `river_network_version_id`, `mesh_version_id`, and `model_package_uri`
- **AND** inactive Basins models remain excluded from default active listings before explicit activation

#### Scenario: River map pages can load Basins segments

- **WHEN** a map client requests a river-network vector tile `/api/v1/tiles/river-network/{basin_version_id}/{z}/{x}/{y}.pbf` for an imported Basins basin version
- **THEN** the backend returns MVT features that each carry the segment's stable `river_segment_id` and a line geometry suitable for MapLibre rendering
