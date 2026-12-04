## MODIFIED Requirements

### Requirement: Production build and SPA deployment are intentional

The frontend production build SHALL be deployable without unexplained bundle warnings or deep-link failures. The build SHALL NOT ship static national geometry: the build output has no `geo/` directory and the API has no `/geo` mount.

#### Scenario: Build and preview deployment checks pass

- **WHEN** frontend build and deployment checks run
- **THEN** large MapLibre/ECharts/vendor chunks MUST be intentionally split or covered by an explicit checked threshold
- **AND** production preview MUST serve deep links such as `/monitoring` through the SPA fallback

#### Scenario: No static geometry is shipped or mounted

- **WHEN** the frontend is built and served by the API
- **THEN** the build output contains no `geo/` directory
- **AND** a request under `/geo/` is answered like any other path that names no built file, with the SPA entry document
