# basin-drilldown-page Specification

## Purpose
Keep the basin drill-down page and basin-detail mode retired: the national map draws no basin to click, and the legacy
`/basins/:basinId` path redirects with replace to `/`, dropping the path parameter and
preserving every other query key.

## Requirements

### Requirement: Basin drill-down page is retired

The system SHALL NOT provide a basin drill-down page or basin-detail mode (#2109 decision B, 2026-09-13). The national map draws no basin to click (basin boundaries are not rendered, `national-overview-page`), and the legacy `/basins/:basinId` path SHALL redirect with `replace` to `/`, dropping the path parameter and preserving every other query key, so the national overview renders with no `basinId` in the URL.

#### Scenario: Legacy basin link lands on the national overview
- **WHEN** an operator opens `/basins/basins_qhh?source=ifs`
- **THEN** the final URL MUST have pathname `/`, keep `source=ifs`, and contain no `basinId` key (the national valid-time correction may add `validTime`)
- **AND** the national overview map MUST render with no back-to-overview control and no basin-scoped segment list or panel
