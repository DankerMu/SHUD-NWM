# meteorology-grid-page

## REMOVED Requirements

### Requirement: Meteorology grid page

**Reason**: no meteorology grid page exists. The only gridded meteorology on the single map page is the past-24h precipitation raster overlay, which has no variable or source control of its own, a fixed opacity, and no contours, cell query, area statistics or comparison.

**Migration**: the overlay is stated by `precipitation-raster-overlay` "Frontend precipitation overlay follows the hydrology selection" (it follows the source, cycle and valid time of the discharge layer, is hidden with a stated reason when its window is incomplete or its cycle is not mirrored, and round-trips through the URL as `precip`); its toggle and the disabled state of unimplemented meteorology layers by `map-layer-timeline-controls` "Layer controls cover hydrology, meteorology, and base groups". The variable and source controls, opacity control, contours, station overlay of the grid tab, cell query, area statistics and comparison widgets are gone.
