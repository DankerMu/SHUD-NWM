## MODIFIED Requirements

### Requirement: Query state carries source, cycle, and precipitation toggle
`M11QueryState` SHALL carry `source` (`gfs|ifs`; `defaultM11QueryState.source` is `'gfs'`, and any value that is not `gfs` or `ifs` after trimming and lower-casing, including the retired `best` and `compare`, parses to `gfs`), `cycle` (RFC3339 or null), `validTime`, and `precip: boolean` (default `true`). The constraint is on the exported surface of `apps/frontend/src/lib/m11/queryState.ts`: `parseM11QueryState` SHALL read `precip=0` as `false` and any other or absent value as `true`; `serializeM11QueryState` SHALL emit `precip=0` when the normalized state has `precip === false` and omit the parameter when it is `true`. Because `serializeM11QueryState` normalizes through `parseM11QueryState(queryParamsFromState(state))` and then rebuilds the query string from an explicit whitelist, the private `queryParamsFromState` helper — which today drops every `false` boolean — MUST be taught to carry `precip: false` through that internal round trip, and `precip` MUST be added to the whitelist; no other boolean's behaviour changes. The `M11Layer` union SHALL remain `'discharge'` only.

#### Scenario: Round trip with precipitation disabled
- **WHEN** `serializeM11QueryState(parseM11QueryState('precip=0'))` is evaluated
- **THEN** the returned query string still contains `precip=0`
- **AND** parsing that returned string yields `precip === false`
- **AND** `needsM11QueryReplacement('precip=0')` is `false`, so the URL is not rewritten away on load

#### Scenario: Serializing an explicit false state
- **WHEN** `serializeM11QueryState({ ...defaultM11QueryState, precip: false })` is evaluated
- **THEN** the result contains `precip=0`

#### Scenario: Default precipitation is on
- **WHEN** the URL has no `precip` parameter
- **THEN** `parseM11QueryState` returns `precip === true`
- **AND** `serializeM11QueryState` of that state omits the `precip` parameter

#### Scenario: Other booleans keep their existing serialization
- **WHEN** a state with `metStations: false` is serialized
- **THEN** the `metStations` parameter is omitted, unchanged from today's behaviour

#### Scenario: Layer enum unchanged
- **WHEN** any code path attempts `layer=precip`
- **THEN** the layer parser falls back to `discharge` and type checking rejects `'precip'` as an `M11Layer`
