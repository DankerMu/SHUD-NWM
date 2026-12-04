## MODIFIED Requirements

### Requirement: API failures SHALL resolve through one normalizer

Every fetch site under `src/` (openapi-fetch `client`, `apiFetch` and raw `fetch` callers) SHALL
surface errors through `api/response.ts::getApiErrorMessage`; the masking wrapper
`getSafeModelAssetErrorMessage` SHALL delegate to it (it already does; its masking layer is a
redaction boundary and stays), `safeM11ErrorMessage` is an M11 label mask that consumes no error
and is not a normalizer, and `apiErrorCode` (which extracts a code, not a message) SHALL parse the
shared `ApiErrorShape` envelope from `api/response.ts` instead of its own shape. The two sites that
once failed silently no longer exist: the uncalled loader in `lib/mvtLayerMetadata.ts` that returned
`[]` on failure was deleted as a dead export (zero callers), and the national basin geometry hook
was deleted because nothing read what it fetched.

#### Scenario: Silent site now records the error

- **WHEN** `src/` is searched for the national basin geometry hook
- **THEN** no definition or caller remains

#### Scenario: Dead loader removed

- **WHEN** `src/` is searched for the former `mvtLayerMetadata` catalog loader
- **THEN** no definition or caller remains
