## MODIFIED Requirements

### Requirement: Map interactivity is decoupled from enrichment loading
The system SHALL split the single `loading` flag in `useOverviewDataStore` into two independent flags so that map interactivity (MVT hit-layer registration) is not gated on non-essential enrichment requests. The flags are `mapBootstrapLoading` and `enrichmentLoading`.

#### Scenario: Initial state before loadOverview
- **WHEN** the store is constructed and `loadOverview` has not yet been called
- **THEN** both `mapBootstrapLoading` and `enrichmentLoading` MUST be `false`
- **AND** `overview` MUST be `null`
- **AND** callers MUST treat the (false, false, null) tuple as "not yet bootstrapped", not as "ready / empty"

#### Scenario: Map bootstrap completes before enrichment
- **WHEN** `loadOverview` runs and the bootstrap critical path settles
- **THEN** the store MUST set `mapBootstrapLoading=false` once basins, runless layers catalog, and the selected layer's valid_time are settled
- **AND** the store MUST keep `enrichmentLoading=true` until pipeline status, queue depth, per-basin versions, and any other non-bootstrap fetch settle, **except** the layer-time enrichment chain — the discharge cycles request, the per-cycle valid-times request, and the precipitation index request — which settles independently: each of the three carries its own scoped state, and `enrichmentLoading` MUST NOT wait on them. Callers needing to know whether the active cycle's valid-time list has arrived MUST read that layer's own state, not this flag
- **AND** the OverviewPage `surfaceSettling` indicator MUST react only to `mapBootstrapLoading || !overview?.bootstrap`, not to `enrichmentLoading`

#### Scenario: Map bootstrap rejection
- **WHEN** the mapBootstrap critical-path fetch (basins or runless layers) rejects
- **THEN** `mapBootstrapLoading` MUST settle to `false` with a scoped bootstrap-error state
- **AND** `enrichmentLoading` MUST NOT block on the failed bootstrap promise
- **AND** OverviewPage MUST render a truthful "bootstrap failed" state rather than an indefinite spinner

#### Scenario: Enrichment failure does not block map
- **WHEN** any enrichment fetch (pipeline, queue, summary, per-basin versions) rejects or yields partialError
- **THEN** the map MUST remain interactive
- **AND** the failure MUST surface as a scoped enrichment error or unavailable badge in the affected panel only

#### Scenario: Bootstrap minimal request set
- **WHEN** the default `gfs+discharge` overview is opened (the national default source is `gfs`)
- **THEN** the mapBootstrap critical path MUST consist of: `fetchBasins`, `fetchLayers(null)` (runless catalog), and resolution of the current layer's valid_time from `metadata.valid_times`
- **AND** the bootstrap MUST NOT depend on `fetchRuns`, `fetchPipelineStatus`, `fetchQueueDepth`, `fetchBasinVersions`, `fetchLayerValidTimes`, the discharge cycles request, or the precipitation index request

### Requirement: A validTime-only query change re-derives the overview without reloading
`useOverviewDataStore.loadOverview` SHALL treat `validTime` as a derivation input, not as request identity. When the query differs from the active overview request only in `validTime` (after the existing `precip` normalisation), the store MUST NOT issue any HTTP request, MUST NOT start a new request generation, and MUST re-derive the validTime-dependent parts of the snapshot from the inputs the active request already holds.

#### Scenario: Timeline step issues no request
- **WHEN** an overview load for a query has settled
- **AND** `loadOverview` is called again with the same query except `validTime`
- **THEN** no request is issued
- **AND** `mapBootstrapLoading`, `enrichmentLoading`, `bootstrapError`, `error`, `cyclesBySource`, `validTimesByCycle` and `precipIndexByCycle` keep their values

#### Scenario: In-flight enrichment survives a timeline step
- **WHEN** a load is still waiting for cycles, per-cycle valid times or the precipitation index
- **AND** `loadOverview` is called with the same query except `validTime`
- **THEN** the pending responses are still written to the store when they arrive
- **AND** the layer states they re-derive use the latest `validTime`

#### Scenario: Consumers follow the new validTime
- **WHEN** a validTime-only call has been made
- **THEN** each layer state's `currentValidTime`, the snapshot `requestScope` (so `overviewSnapshotMatchesQuery` matches the new query) and the summary freshness and `sourceSelection.validTime` reflect the new `validTime`
- **AND** the store state equals what a fresh load of the new query would produce from the same responses

#### Scenario: Identity change still reloads
- **WHEN** `loadOverview` is called with a query that differs in `source`, `cycle`, `layer`, `basinVersionId`, `riverNetworkVersionId` or `q`
- **THEN** a new request generation starts exactly as before this requirement

#### Scenario: Identical query after settle still reloads
- **WHEN** a load has settled and `loadOverview` is called again with an identical query (for example after `OverviewPage` remounts)
- **THEN** a new request generation starts as before this requirement, so expired cache entries are refetched and a failed bootstrap is retried
