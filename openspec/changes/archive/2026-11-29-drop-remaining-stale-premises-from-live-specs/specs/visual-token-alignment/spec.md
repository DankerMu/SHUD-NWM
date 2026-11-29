## REMOVED Requirements

### Requirement: Deterministic visual evidence
**Reason**: It describes the M15 screenshot evidence generator (stubbed external map hosts, a manifest SHA, a per-PR CI run). At the current HEAD `apps/frontend/e2e/m15-visual-conformance.spec.ts` is one smoke test that mocks `/api/v1/**` and writes no manifest, and `.github/workflows/m15-visual-evidence.yml` has only a `workflow_dispatch` trigger; it checks out `evidence_sha`, so only a replay of an older commit still runs that commit's generator. Same case as the two capabilities marked historical baseline on 2026-11-29 (`responsive-screenshot-evidence`, `visual-regression-governance`).
**Migration**: None for behaviour. The record of how the evidence was generated stays in `apps/frontend/e2e/m15-visual-evidence.md` (marked historical baseline) and in `openspec/specs/responsive-screenshot-evidence/spec.md`.
