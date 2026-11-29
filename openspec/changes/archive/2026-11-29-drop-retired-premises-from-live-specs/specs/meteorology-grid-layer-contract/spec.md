## REMOVED Requirements

### Requirement: Meteorology grid metadata contract

**Reason**: nothing serves or reads this contract. `openapi/nhms.v1.yaml` has no route that returns grid-product metadata, a grid-cell query or an area statistic, and no code under `apps/api`, `services`, `packages` or `apps/frontend/src` names a grid-cell query URL, an area-stat query, a restricted reason or a maximum area. The grid page the five scenarios describe does not exist: `/meteorology` is a redirect to `/` (`apps/frontend/src/App.tsx`).

**Migration**: nothing replaces the contract. The one gridded meteorology product on the single-map page is the past-24h precipitation raster overlay, stated by `precipitation-raster-overlay` ("Precipitation endpoints and catalog entry", "Frontend precipitation overlay follows the hydrology selection"); the disabled state of meteorology layers that are not implemented is stated by `map-layer-timeline-controls` ("Layer controls cover hydrology, meteorology, and base groups"). This was the capability's only requirement, so the capability is retired.
