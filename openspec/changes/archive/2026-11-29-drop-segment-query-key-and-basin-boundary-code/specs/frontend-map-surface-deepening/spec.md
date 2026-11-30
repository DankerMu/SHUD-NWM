## MODIFIED Requirements

### Requirement: Map responsibilities move by complete owner families
The M11 map extraction SHALL move pure GeoJSON/source builders, MapLibre
primitive renderers, interaction dispatch, camera/error state, and popup/
selection coordination by complete owner families rather than by arbitrary
line ranges.

#### Scenario: pure builders move
- **WHEN** selected-segment, national-river, or registered
  overlay builders move to helper modules
- **THEN** serialization budgets, geometry sanitization, MVT metadata checks,
  source keys, layer paint, unavailable reasons, and exported helper contracts
  remain unchanged

#### Scenario: interaction dispatch moves
- **WHEN** hover/click hit-testing moves to a controller or hook
- **THEN** the click priority remains station cluster before station point before the
  renderable overlay's hit-layer feature, and cursor/hover state remains unchanged
