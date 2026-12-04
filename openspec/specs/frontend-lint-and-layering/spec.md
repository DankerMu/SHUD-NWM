# frontend-lint-and-layering Specification

## Purpose
The frontend has a lint gate, `pages/` is a leaf layer, status types come from the generated OpenAPI types, and API failures take one path.

## Requirements

### Requirement: ESLint SHALL run with exactly three rules and gate CI
`apps/frontend/eslint.config.js` (flat config, using `typescript-eslint`, `eslint-plugin-import-x` and `eslint-import-resolver-typescript` so `@/` aliases resolve) SHALL enable `@typescript-eslint/no-explicit-any` (error), `import-x/no-cycle` (error) and `no-restricted-imports` (error) forbidding imports of `@/pages/**` and relative paths into `src/pages/` from files under `src/stores`, `src/components`, `src/lib`, `src/api` and `src/hooks`; the `no-restricted-imports` block SHALL carry `ignores: ["**/__tests__/**", "**/*.test.*"]` so test files that import page helpers keep passing. `package.json` SHALL define `"lint": "eslint src"`.

#### Scenario: Upward import fails lint
- **WHEN** a non-test file under `src/stores` imports from `@/pages/x`
- **THEN** `pnpm lint` exits non-zero naming `no-restricted-imports`

#### Scenario: Alias cycle fails lint
- **WHEN** two files under `src/lib` import each other through `@/lib/...`
- **THEN** `pnpm lint` exits non-zero naming `import-x/no-cycle`

### Requirement: CI SHALL run the lint and generated-type checks
The `frontend-build` job in `.github/workflows/ci.yml` SHALL run `pnpm check:api-types` after the typecheck steps and, once the lint gate exists, `pnpm lint`.

#### Scenario: Generated types drift fails CI
- **WHEN** `openapi/nhms.v1.yaml` changes without regenerating `src/api/types.ts`
- **THEN** the `frontend-build` job fails at `check:api-types`

### Requirement: `pages/` SHALL be a leaf layer
The hydro-met bootstrap SHALL live at `src/stores/hydroMetBootstrap.ts`; no module SHALL exist at `src/pages/hydroMet/bootstrap.ts`. No non-test file outside `src/pages` and `src/App.tsx` SHALL import from `src/pages`. `import-x/no-cycle` SHALL report zero cycles over `src/`.

#### Scenario: No directory cycle remains
- **WHEN** `pnpm lint` runs on `src/`
- **THEN** `import-x/no-cycle` reports nothing

#### Scenario: The bootstrap is not reintroduced under pages
- **WHEN** the source tree is listed
- **THEN** `src/stores/hydroMetBootstrap.ts` exists and `src/pages/hydroMet/bootstrap.ts` does not

### Requirement: Status types SHALL be generated aliases with one failed-status set
`src/lib/constants.ts` SHALL define `PipelineStatus` and `JobStatus` as aliases of the generated `components["schemas"]` types in `src/api/types.ts` and SHALL export one `FAILED_STATUSES` constant; `components/monitoring/BasinFailures.tsx` and `JobsTable.tsx` SHALL import it instead of defining their own sets. `FAILED_STATUSES` keeps its current members; whether `reservation_lost` joins it is out of scope.

#### Scenario: Generated enum change propagates
- **WHEN** a status value is added to the OpenAPI schema and types are regenerated
- **THEN** `pnpm typecheck` surfaces every exhaustive switch over `PipelineStatus` that misses it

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

#### Scenario: National basin geometry hook removed

- **WHEN** `src/` is searched for the national basin geometry hook
- **THEN** no definition or caller remains

#### Scenario: Dead loader removed

- **WHEN** `src/` is searched for the former `mvtLayerMetadata` catalog loader
- **THEN** no definition or caller remains
