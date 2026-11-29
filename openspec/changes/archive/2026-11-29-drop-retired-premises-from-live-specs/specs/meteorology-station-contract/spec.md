## ADDED Requirements

### Requirement: Station inventory and forcing-series contract
The system SHALL expose the meteorological station inventory through `GET /api/v1/met/stations` and per-station
forcing series through `GET /api/v1/met/stations/{station_id}/series`. An inventory row SHALL carry a stable
`station_id`, its `basin_version_id`, the station name, longitude, latitude and elevation. A series response SHALL
carry the `model_id`, `source_id` and `cycle_time` it was read for and forcing values for `PRCP`, `TEMP`, `RH`,
`wind` and `Rn`. `Press` is not served by the series route: it is omitted, and a variable without points is omitted
rather than synthesised. Inventory and series responses SHALL stay bounded by pagination, a point limit and
truncation metadata. The routes themselves are specified by `forecast-api` ("Met station query") and
`met-station-series-api`; the station overlay and the station curve window that read them by
`met-station-cluster-layer` and `map-feature-popups`.

#### Scenario: Station inventory
WHEN a client lists stations for a `basin_version_id` or a `model_id`
THEN it can narrow the list with `search`, a case-insensitive substring match on station id and station name, and page it with `limit` and `offset`
AND rows are ordered by `station_id` and the response carries `total_count`
AND a `qc_status` filter filters no row: the response's `filters` block reports it unavailable with a reason

#### Scenario: Forcing unavailable
WHEN a requested variable is `Press`, is unknown, or has no point in the requested range
THEN the series response omits that variable, and the station curve window draws no curve for a variable missing from the response and says so instead of rendering synthetic samples
AND when the station's forcing file for the requested model, source and cycle is missing, the route returns `STATION_FORCING_FILE_NOT_FOUND` instead of an empty success

#### Scenario: Bounded station inventory and series
WHEN station inventory or forcing series exceed the page size or the point limit
THEN the inventory returns one page with `total_count`, and a series cut by the limit is marked `truncated` with its returned point count and time bounds
AND the station overlay and the station curve window mark a truncated result as truncated instead of presenting it as complete

## REMOVED Requirements

### Requirement: Meteorology station contract

**Reason**: the requirement was written for the station page, which is retired (`/meteorology` redirects to `/`, `apps/frontend/src/App.tsx`), and half of what it lists is not exposed by any code. The inventory (`packages/common/forecast_store.py::list_met_stations`) has no completeness, QC status or latest-data-time field, orders by `station_id` only, and reports the `qc_status` filter as unavailable. The series reader (`packages/common/object_store_forcing.py::read_station_forcing_csv`) returns no missing or anomalous intervals, no per-variable QC status (every point carries `quality_flag` `ok`) and no list of unavailable variables with a reason. No route or frontend code has adjacent-station relationships. Scenarios "Station list" (sort by latest data time), "Partial QC" and "Adjacent stations" therefore describe nothing that exists, and openspec cannot drop a scenario from a requirement it keeps.

**Migration**: the parts the code implements are restated by the new requirement "Station inventory and forcing-series contract" of this capability: inventory identity and location, search, pagination, the five served variables, `Press` omitted, no synthetic samples, bounded responses. Completeness and QC status, latest data time, missing or anomalous intervals and adjacent-station relationships are not replaced.
