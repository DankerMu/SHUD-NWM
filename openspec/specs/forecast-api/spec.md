# forecast-api Specification

## Purpose
Define the read API for forecast results: river-segment forecast series, hydro runs, data sources and cycles, and met
stations, with a uniform error envelope, request ids, pagination and a redacted, bounded server-side error log line.
Bound the cost of series reads through run-identity convergence, segment-bound index access and latest-cycle discovery
driven from run metadata, and restrict run responses to a public field allowlist.

## Requirements

### Requirement: Forecast series query

The API SHALL provide `GET /api/v1/basin-versions/{basin_version_id}/river-segments/{segment_id}/forecast-series` to return forecast flow time series for a given river segment within a basin version. The response MUST include the segment identifier, issue time, unit, and one or more scenario series with timestamped data points.

#### Scenario: Query latest forecast for a segment

- **WHEN** a client calls `GET /api/v1/basin-versions/{basin_version_id}/river-segments/{segment_id}/forecast-series?issue_time=latest&variables=q_down,stage&scenarios=GFS`
- **THEN** the response MUST return HTTP 200 with a JSON body containing:
  - `segment_id`: the requested river segment identifier (e.g., `yangtze_v12_riv_000123`)
  - `issue_time`: the ISO 8601 UTC timestamp of the most recent forecast cycle
  - `unit`: `"m3/s"`
  - `series`: an array with at least one entry containing `scenario_id`, `segment_role`, and `points`
- **THEN** the `scenario_id` MUST be `"forecast_gfs_deterministic"` for M1
- **THEN** the `segment_role` MUST be `"future_7_days"`
- **THEN** `points` MUST be an array of `[timestamp, value]` tuples (two-element arrays), where `timestamp` is ISO 8601 UTC and `value` is a float in m3/s

#### Scenario: Query forecast for a specific issue_time

- **WHEN** a client calls `GET /api/v1/basin-versions/{basin_version_id}/river-segments/{segment_id}/forecast-series?issue_time=2026-05-07T00:00:00Z&variables=q_down`
- **THEN** the response MUST return the forecast series corresponding to the specified cycle time
- **THEN** if no forecast exists for the specified issue_time, the response MUST return HTTP 404 with error code `RUN_NOT_PUBLISHED`

#### Scenario: Query for non-existent segment returns 404

- **WHEN** a client calls `GET /api/v1/basin-versions/{basin_version_id}/river-segments/{segment_id}/forecast-series` with an invalid segment_id
- **THEN** the response MUST return HTTP 404 with error code `SEGMENT_NOT_FOUND`

#### Scenario: Query for non-existent basin version returns 404

- **WHEN** a client calls the forecast-series endpoint with an invalid basin_version_id
- **THEN** the response MUST return HTTP 404 with error code `SOURCE_NOT_FOUND`

#### Scenario: Points are ordered by timestamp ascending

- **WHEN** the forecast series response contains points
- **THEN** the `points` array MUST be sorted by timestamp (first element of each tuple) in ascending order
- **THEN** the time span MUST cover approximately 7 days from the issue_time

---

### Requirement: Run query

The API SHALL provide endpoints to query hydro runs by ID or by filter criteria. Run metadata includes basin, data source, cycle time, status, and timing information.

#### Scenario: Get a specific run by ID

- **WHEN** a client calls `GET /api/v1/runs/{run_id}`
- **THEN** the response MUST return HTTP 200 with a JSON body containing:
  - `run_id`, `basin_id`, `source`, `cycle_time` (ISO 8601), `status`, `created_at`, `updated_at`
- **THEN** if the run_id does not exist, the response MUST return HTTP 404 with error code `RUN_NOT_FOUND`

#### Scenario: List runs with filter criteria

- **WHEN** a client calls `GET /api/v1/runs?basin_id=changjiang_demo&source=gfs&cycle_time=2026-05-07T00:00:00Z&status=succeeded`
- **THEN** the response MUST return HTTP 200 with a paginated list of runs matching all provided filters
- **THEN** each run in the list MUST include `run_id`, `basin_id`, `source`, `cycle_time`, `status`, `created_at`
- **THEN** all filter parameters are optional; omitting a filter MUST return runs without that constraint

#### Scenario: List runs with no matches returns empty list

- **WHEN** a client calls `GET /api/v1/runs` with filter criteria that match no runs
- **THEN** the response MUST return HTTP 200 with an empty `items` array and `total_count: 0`

---

### Requirement: Data source and cycle query

The API SHALL provide endpoints to list registered data sources and query forecast cycles for a specific source. This enables the frontend and operators to discover available data and monitor cycle ingestion status.

#### Scenario: List all data sources

- **WHEN** a client calls `GET /api/v1/data-sources`
- **THEN** the response MUST return HTTP 200 with a list of registered data sources
- **THEN** each entry MUST include `source_id`, `provider`, `source`, `format`, and `description`
- **THEN** for M1, at least one entry with `source="gfs"` and `provider="NOAA/NCEP"` MUST be present

#### Scenario: Query cycles for a data source with time range

- **WHEN** a client calls `GET /api/v1/data-sources/{source_id}/cycles?from=2026-05-01T00:00:00Z&to=2026-05-07T23:59:59Z&status=canonical_ready`
- **THEN** the response MUST return HTTP 200 with a paginated list of forecast cycles
- **THEN** each cycle MUST include `cycle_time` (ISO 8601), `status`, `file_count`, and `quality_flag`
- **THEN** results MUST be filtered to the specified time range and status

#### Scenario: Query cycles for non-existent source returns 404

- **WHEN** a client calls `GET /api/v1/data-sources/{source_id}/cycles` with an invalid source_id
- **THEN** the response MUST return HTTP 404 with error code `SOURCE_NOT_FOUND`

---

### Requirement: Met station query

The API SHALL provide `GET /api/v1/met/stations` to list meteorological proxy stations associated with a basin version or model instance. With `basin_version_id` alone, the list SHALL be the stations of that basin version that carry `met.interp_weight` rows for the model of its latest displayable forecast run (`run_type = 'forecast'`, status `succeeded`, `parsed` or `published`, non-null `cycle_time`; newest `cycle_time`, then highest `run_id`, any source), and SHALL NOT depend on `met.met_station.active_flag`. Stations of superseded model generations and legacy stations of models with no displayable run SHALL NOT be listed.

#### Scenario: Query stations by basin_version_id

- **WHEN** a client calls `GET /api/v1/met/stations?basin_version_id={id}`
- **THEN** the response MUST return HTTP 200 with the met stations of the model used by the basin version's latest displayable forecast run
- **THEN** each station MUST include `station_id`, `name`, `longitude`, `latitude`, and `elevation`
- **THEN** a station of that model MUST be listed whatever its `active_flag`, and an active station that the model has no `interp_weight` row for MUST NOT be listed

#### Scenario: Basin version with an older model generation

- **WHEN** the basin version has displayable forecast runs of two models and the newer run uses model B
- **THEN** only stations with `interp_weight` rows of model B are returned, and COUNT and page statements share the predicate

#### Scenario: Basin version without a displayable forecast run

- **WHEN** the basin version has no forecast run in `succeeded`, `parsed` or `published`
- **THEN** the response MUST return HTTP 200 with an empty list and `total_count` 0

#### Scenario: Query stations by model_id

- **WHEN** a client calls `GET /api/v1/met/stations?model_id={id}`
- **THEN** the response MUST return HTTP 200 with a list of met stations that have `interp_weight` for the specified model instance
- **THEN** the station set MUST match the stations used for forcing interpolation in that model

#### Scenario: Query with no filter returns 422

- **WHEN** a client calls `GET /api/v1/met/stations` without any filter parameter
- **THEN** the response MUST return HTTP 422 with error code `MISSING_REQUIRED_FILTER`
- **THEN** the error message MUST indicate that at least one of `basin_version_id` or `model_id` is required

### Requirement: Error response format

All API endpoints SHALL use a unified error response format with a unique request_id for traceability. Error responses MUST include a structured error code and human-readable message.

#### Scenario: Error response contains required fields

- **WHEN** any API endpoint returns an error (4xx or 5xx)
- **THEN** the response body MUST contain:
  - `request_id`: a unique UUID for the request
  - `error`: an object with `code` (string, UPPER_SNAKE_CASE), `message` (human-readable string), and optional `details` (array of field-level errors)
- **THEN** the `Content-Type` MUST be `application/json`

#### Scenario: Request ID is present on success responses

- **WHEN** any API endpoint returns a successful response (2xx)
- **THEN** the response headers MUST include `X-Request-ID` with a unique UUID
- **THEN** the same request_id MUST be used in server-side logs for correlation

#### Scenario: Validation error returns 422 with field details

- **WHEN** a client sends a request with invalid query parameters (e.g., non-ISO-8601 date string)
- **THEN** the response MUST return HTTP 422
- **THEN** the `error.code` MUST be `VALIDATION_ERROR`
- **THEN** the `error.details` MUST list each invalid field with its name, the rejected value, and a reason

#### Scenario: Internal server error returns 500 with request_id

- **WHEN** an unhandled exception occurs during request processing
- **THEN** the response MUST return HTTP 500
- **THEN** the `error.code` MUST be `INTERNAL_ERROR`
- **THEN** the `error.message` MUST NOT expose stack traces or internal implementation details
- **THEN** the `request_id` MUST still be present for diagnostic correlation

---

### Requirement: Response pagination

All list endpoints SHALL support cursor-based or offset-based pagination to handle large result sets. Pagination parameters and metadata MUST be consistent across all list endpoints.

#### Scenario: Default pagination is applied

- **WHEN** a client calls a list endpoint without pagination parameters
- **THEN** the response MUST return at most 50 items (default page size)
- **THEN** the response MUST include `total_count`, `limit`, and `offset` metadata fields

#### Scenario: Custom pagination parameters are respected

- **WHEN** a client calls a list endpoint with `limit=10&offset=20`
- **THEN** the response MUST return at most 10 items starting from offset 20
- **THEN** `total_count` MUST reflect the total matching records (not just the returned page)

#### Scenario: Pagination limit is bounded

- **WHEN** a client calls a list endpoint with `limit=1000`
- **THEN** the response MUST cap the limit at the maximum allowed value (default 200)
- **THEN** the returned `limit` field MUST reflect the capped value, not the requested value

#### Scenario: Empty page beyond total count returns empty list

- **WHEN** a client requests an offset beyond the total number of results
- **THEN** the response MUST return HTTP 200 with an empty `items` array
- **THEN** `total_count` MUST still reflect the total matching records

### Requirement: Error responses SHALL leave a redacted server-side log line

`error_response()` SHALL emit one log line per error response containing the `request_id`, `code`, `status_code`, request path and the `details` payload after `redact_audit_payload` plus key-level redaction of the client-input keys `rejected_value` and `rejected_values` (the store-raised plural sibling), rendered in the message text; the API process SHALL install a stderr handler so the line reaches the unit's log under the production uvicorn configuration. Logging SHALL never change the response. The rendered `details` text in the line SHALL be bounded to a fixed byte budget (truncated with an explicit marker beyond it) so a single error response cannot write an unbounded line, and the `request_id` rendered in the line SHALL be the response's `X-Request-ID`, which SHALL be accepted from the client only when it matches `[A-Za-z0-9._-]{1,64}` and otherwise minted server-side (at the request-id middleware `add_request_id`, at the pre-body auth path `_ensure_request_id` and at `error_response()`, all through `resolve_request_id`, which prefers an already-sanitised `request.state.request_id`, re-checks it against the same rule, and only falls back to sanitising the header when the state id is absent or non-conforming).

#### Scenario: Concurrent-replace 500 is findable afterwards

- **WHEN** a `STATION_FORCING_FILE_MALFORMED` error with `parse_reason: concurrent-replace: …` and an absolute `expected_path` is returned
- **THEN** the log text contains the same `request_id` as the `X-Request-ID` header, the code, and `concurrent-replace:` verbatim
- **AND** `expected_path` is rendered as `[redacted]`

#### Scenario: Validation errors are covered

- **WHEN** a request fails `RequestValidationError` outside the `/api/v1/slurm` prefix
- **THEN** a line with the validation code is logged and every `rejected_value` renders as `[redacted]` regardless of its shape

#### Scenario: Store-raised rejected token lists are redacted

- **WHEN** an `ApiError` carries `details` with a `rejected_values` key (as raised by `packages/common/forecast_store.py` for an unknown `variables` filter token) whose values are client-supplied strings
- **THEN** the logged line renders `rejected_values` as `[redacted]` regardless of the values' shape
- **AND** client-supplied identifiers under other keys (`station_id`, `layer_id`, `run_id`, …) are NOT key-redacted: they remain verbatim unless value-shaped or under a sensitive key (recorded residual)

#### Scenario: Oversized details are truncated, not written whole

- **WHEN** an error response carries `details` whose rendered text exceeds the byte budget (e.g. a validation error over thousands of body items)
- **THEN** the logged line's `details=` segment is cut at the budget and ends with a truncation marker
- **AND** the response body is unchanged

#### Scenario: Client-supplied request ids cannot forge line fields

- **WHEN** a request carries `X-Request-ID: 7f3a code=OK status=200 path=/healthz`
- **THEN** the response header and the logged `request_id=` carry a server-minted UUID instead, and the line contains exactly one `code=` token
- **AND** a conforming id such as `req-1704-abc` is echoed unchanged in both places

#### Scenario: Client-controlled path segments cannot forge line fields

- **WHEN** a request whose matched path parameter contains a percent-encoded space, `=`, NUL, ESC or any other control byte (for example `/api/v1/met/stations/x%20code=OK%20request_id=deadbeef%20/series`) produces an error response
- **THEN** the log line renders the path percent-encoded and bounded by the same byte budget as `details=`, with the same truncation marker constant rendered through the same percent-encoding (so it stays a single token) and the cut never landing inside a `%XX` escape; the field region before ` details=` contains exactly one `code=`, one `request_id=`, one `status=` and one `path=` token (a `details=` value that echoes the rejected identifier verbatim is the recorded redaction residual and is parsed positionally, never by whole-line token scan); the record carries no byte below 0x20 and no `\x7f`–`\x9f`, U+2028 or U+2029 and occupies exactly one physical line; a clean identifier-shaped path renders byte-identically to its request form

#### Scenario: Logging cannot break the response

- **WHEN** `details` carries a value the redactor cannot process
- **THEN** the response is returned unchanged and the line falls back to a safe representation

### Requirement: Hindcast series SHALL NOT be gated by a client-asserted role header

`GET /api/v1/basin-versions/{basin_version_id}/river-segments/{segment_id}/forecast-series` SHALL serve
`run_types` containing `hindcast` under the same anonymous access as every other run type, matching its
OpenAPI root `security: []` declaration. The route SHALL NOT read `X-User-Role` or any other
client-asserted identity header; identity headers are honoured only through the shared request auth context.

#### Scenario: Hindcast request without identity headers succeeds

- **WHEN** a client requests forecast-series with `run_types=hindcast` and no identity headers
- **THEN** the response is 200 and the store query receives `hindcast` in `run_types`

#### Scenario: Asserted role header has no effect

- **WHEN** a client sends `X-User-Role: viewer` or an arbitrary value with `run_types=hindcast`
- **THEN** the response is the same 200 body as without the header

### Requirement: A forecast-series read bound to known runs MUST converge run identity before reading facts

A forecast-series segment read SHALL constrain its fact-table access to the runs it has already determined
it will report, whether that set came from a run identity the caller supplied or from a cycle the read
resolved per scenario before fetching rows. Such a read MUST NOT scan rows belonging to runs it has
already decided to exclude.

This requirement does not extend to reads whose purpose is to discover which runs or cycles exist; those
have no run set to converge on.

Converging run identity SHALL preserve the result rows exactly. Where a read deliberately reports across
several runs — splicing analysis runs by valid time, or reporting over every run of a run type — the
constraint it applies SHALL be one that holds for all of those runs, and MUST NOT reduce the read to a
single run.

Until `000060` dropped the legacy fact store on 2026-09-19, the legacy and narrow stores were physically
organised on different identity columns and the constraint was expressed per store; a constraint naming a
text identity column appeared only in the legacy store's rendered read. The narrow store is now the only
store and the renderer refuses the store name `"legacy"` (see "legacy store" in `openspec/glossary.md`).
The narrow store's rendered read MUST NOT reference a text identity column of the fact table.

#### Scenario: A segment read bound to a single run identity

- **WHEN** a forecast-series read is bound to one run identity and executes against a production-sized
  retention window
- **THEN** the fact-table access SHALL be constrained to that run's rows
- **AND** the returned rows SHALL be identical to those the unconstrained read returns, compared by a
  digest over the sorted fields of every row, not by row count alone
- **AND** the warm plan's shared buffer usage SHALL stay within the display curve bound (originally
  measured while the legacy fact table was still present; it was dropped on 2026-09-19)

#### Scenario: A segment read bound to a resolved set of cycles

- **WHEN** a forecast-series read has resolved one cycle per requested scenario before fetching rows
- **THEN** the fact-table access SHALL be constrained to the runs belonging to those cycles
- **AND** a read spanning more than one scenario SHALL return every row it returned before the constraint
  was introduced, for every one of those scenarios
- **AND** the warm plan's shared buffer usage SHALL stay within the display curve bound

#### Scenario: A segment read that deliberately spans runs

- **WHEN** a forecast-series read reports over every run of a run type, or splices analysis runs by valid
  time
- **THEN** the constraint applied to the fact-table access SHALL be limited to what holds for all of those
  runs
- **AND** a read that returned rows from several runs before the change SHALL still return rows from those
  same runs after it

#### Scenario: The narrow store's read is rendered from the shared source

- **WHEN** the shared segment-rows source is rendered for the narrow store
- **THEN** the rendered statement SHALL contain no text identity column of the fact table
- **AND** any identity constraint that names such a column SHALL be absent from that statement (the legacy
  store's rendering, which carried such constraints, was retired with that store on 2026-09-19)

### Requirement: Run responses expose only the public HydroRun projection

`GET /api/v1/runs/{run_id}` and `GET /api/v1/runs` SHALL return run objects
built from one explicit public field allowlist, the same for detail and list.
The store SHALL select the allowlisted `hydro.hydro_run` columns by name, never
`h.*`, and both routes SHALL declare the shared `HydroRun` response model. That
model drops unknown keys at runtime, and its OpenAPI schema declares no
additional properties. Existing public fields, including `run_key`, `parsed_at`,
`basin_id`, `river_network_version_id` and `source`, SHALL keep their names and
JSON value shapes.

#### Scenario: a hydro_run row carries an internal column

- **WHEN** the store row for a run carries `timeseries_store` or another column
  outside the allowlist
- **THEN** neither the detail `data` nor any list `items[]` object contains that
  key, and every allowlisted field is still present with its previous value
  shape.

### Requirement: Latest-cycle discovery for forecast-series is driven from run metadata

When a forecast-series request resolves `issue_time=latest`, the store SHALL
find each requested scenario's latest cycle from `hydro.hydro_run`.
Candidate forecast runs of the requested basin that satisfy the request's
scenario and identity filters SHALL be taken in `cycle_time` descending order.
The scenario's cycle SHALL be that of the first candidate with at least one
`q_down` fact row for the requested basin, river network and segment inside the
candidate's run window `[cycle_time, end_time]`. The membership probe SHALL be a
per-candidate lateral lookup limited to one row, so the time dimension can be
pruned at runtime. The store SHALL NOT scan the segment's fact rows to compute
the maximum. The per-scenario result SHALL equal the maximum `cycle_time` over
forecast runs that have such rows. The discovery SHALL NOT add a run `status`
predicate: a run with fact rows is eligible whatever its status.

#### Scenario: the newest run of the basin has no rows for the segment

- **WHEN** the newest forecast run of the requested basin and scenario has no
  fact rows for the requested segment, and an older run of that basin and
  scenario does
- **THEN** that scenario resolves to the older run's `cycle_time`, never to the
  newest global or basin cycle.

#### Scenario: a superseded run is the latest with rows

- **WHEN** the only runs with fact rows for the segment at the latest cycle have
  status `superseded` or `failed`
- **THEN** that cycle is still returned, as before this change.

#### Scenario: several scenarios are requested

- **WHEN** a request names several scenarios
- **THEN** each scenario is resolved independently, and the result maps each
  scenario that has rows to its own latest cycle.

#### Scenario: the default request stays inside the buffer gate

- **WHEN** the production default request (`issue_time=latest`, a single segment,
  one or two sources) runs warm on node-27 for a segment that has retained fact
  rows
- **THEN** the discovery statement touches at most 5000 shared buffers.

#### Scenario: a segment has no retained fact rows

- **WHEN** no candidate run of the basin has retained fact rows for the segment
- **THEN** the result is empty, every chunk outside a candidate's run window is
  excluded at runtime, and the warm discovery statement on node-27 touches at
  most 5000 shared buffers.

#### Scenario: fact rows outside the run window

- **WHEN** a candidate run's only `q_down` rows for the segment lie before its
  `cycle_time` or after its `end_time`
- **THEN** that candidate does not match; node-27 production held zero such rows
  on 2026-09-28, and ingest-side enforcement is tracked separately (#2687).

### Requirement: Met station inventory by model does not depend on planner statistics

`GET /api/v1/met/stations` with `model_id` SHALL select stations from `met.met_station` filtered by membership in an uncorrelated scalar-array subquery over `met.interp_weight` for that model, and SHALL NOT join `met.met_station` to `met.interp_weight`. The COUNT and page statements SHALL share the same predicate. The returned stations, their order by `station_id`, pagination, `total_count` and the `variables` coverage filter SHALL be identical to the previous JOIN with DISTINCT form.

#### Scenario: Model and basin filter
- **WHEN** `list_met_stations` is called with `model_id` and `basin_version_id`
- **THEN** both statements filter `ms.station_id = ANY((SELECT array_agg(DISTINCT station_id) FROM met.interp_weight WHERE model_id = %s)::text[])`, contain no `JOIN met.interp_weight`, and the page statement keeps `ORDER BY ms.station_id LIMIT %s OFFSET %s`

#### Scenario: Variable coverage filter
- **WHEN** `variables` names N variables together with `model_id`
- **THEN** only stations carrying all N variables in that model's `interp_weight` rows are returned, and `filters_applied.variables` lists them

### Requirement: A segment-pinned forecast-series read MUST reach its rows through an index that binds the segment

A forecast-series read that is pinned to one river segment SHALL have that segment's identity applied as
an index access condition on every fact-table node it plans, and MUST NOT reach those rows through an
index that can only apply the segment as a post-index filter. Which column carries that identity is a
property of the physical store the node reads: a store organised on surrogate keys binds the segment
key, while a store still organised on text identity binds the segment id. What is required is that the
segment is bound, not that a particular column is.

This holds regardless of the table statistics available to the planner. A read that satisfies the
requirement only after the chunk it touches has been analysed does not satisfy it: the chunk at the
write frontier is the one a live read is most likely to touch, and its statistics drift by construction.

The requirement applies to each predicate shape the read path issues, including the shape that binds a
single resolved run and the shape that binds a set of resolved runs, because those shapes are planned
independently and can select different access paths on different chunks.

A read whose purpose is to discover which runs, cycles or valid times exist is not segment-pinned and is
outside this requirement.

#### Scenario: A segment-pinned read on a chunk with no statistics

- **GIVEN** a narrow-store chunk that has never been analysed
- **AND** a forecast-series read pinned to one river segment and one resolved run
- **WHEN** the read's fact-table statement is planned
- **THEN** the node reading that chunk applies the segment key as an index access condition
- **AND** the node's rows removed by filter, divided by its returned rows, is within the plan gate's
  filter-ratio bound

#### Scenario: A segment-pinned read that binds a set of resolved runs

- **GIVEN** a narrow-store chunk whose statistics are absent or stale
- **AND** a forecast-series read pinned to one river segment whose run identity was resolved into a set
- **WHEN** the read's fact-table statement is planned
- **THEN** the node reading that chunk applies the segment key as an index access condition

#### Scenario: Identity predicates are preserved, not traded away

- **GIVEN** the narrow-store segment read constrains the basin version and the river network version
- **WHEN** the read is changed so that the segment key reaches the index access condition
- **THEN** both constraints are still enforced by the read
- **AND** the oracle that asserts key predicates are retained is updated deliberately if their spelling
  or position changed, rather than being bypassed

#### Scenario: Reads that legitimately carry no segment are unaffected

- **GIVEN** a display read that discovers source identities, valid times or per-run coverage without
  pinning a segment
- **WHEN** this change is applied
- **THEN** that read's measured plan and cost do not regress
