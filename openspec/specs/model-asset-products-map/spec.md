# model-asset-products-map Specification

## Purpose
Define the product asset list and mini map shown for a selected model: assets render with stable IDs and checksums,
and the map previews basin and river geometry. Fixed budgets bound both, so missing or oversized geometry yields an
explicit notice instead of an unsafe render, and the list shows a capped number of assets with a truncation note.
## Requirements
### Requirement: Model asset products and mini map
The page SHALL show associated product assets and a small basin/river map for the selected model.

#### Scenario: Assets available
WHEN product asset metadata and geometry are available
THEN asset list and mini map render with stable IDs and checksums

#### Scenario: Geometry unavailable
WHEN boundary/river geometry is unavailable or over budget
THEN mini map shows `暂无空间预览` for missing geometry or `空间几何超出预览预算` for geometry above 50 features or 2,000 coordinate vertices
AND does not render unsafe large geometry

#### Scenario: Product list over budget
WHEN product asset metadata exceeds the page budget
THEN the product list renders at most 12 displayed assets with stable IDs and checksums
AND shows `仅显示前 12 个资产`

