# visual-regression-governance Specification

## Purpose
Define how visual evidence is reviewed and when a visual regression blocks a change: pull requests touching shared
visual components or map-first pages reference current screenshot evidence and explain acceptable deltas, text
overflow, overlapping panels and lost accessible names fail conformance, and evidence manifests carry the real
checked-out commit SHA and list exactly the uploaded screenshots.

Archive status:
- status: historical baseline
- current_authority: .github/workflows/ci.yml (job frontend-e2e); docs/runbooks/node-27-bringup-checklist.md (C1-C4 live receipts); docs/governance/DOC_STATUS.md#agent-and-artifact-ownership
- superseded_by: none
- status_since: 2026-11-29
- archive_scope: section
- retained_for: record of the M15 (#176) visual review rules, still written out in apps/frontend/e2e/m15-visual-evidence.md; no PR gate applies them, the M15 lane being the manual workflow .github/workflows/m15-visual-evidence.yml (job "Historical M15 Mocked Visual Evidence") that replays one chosen commit, and the spec it runs at HEAD is one smoke test that produces no manifest

## Requirements
### Requirement: Visual regression governance
The project SHALL define how visual evidence is reviewed and when regressions block implementation.

#### Scenario: New visual PR
WHEN a PR changes shared visual components or map-first pages
THEN the PR updates or references current screenshot evidence and explains acceptable deltas

#### Scenario: Failure criteria
WHEN text overflows, panels overlap, or controls lose accessible names
THEN visual conformance fails until corrected or explicitly scoped out

#### Scenario: Review checklist
WHEN M15 closes
THEN progress or governance documentation lists required routes, extended routes, viewports, state labels, evidence path, SHA metadata, acceptable deltas, and blocking visual regressions

#### Scenario: Evidence SHA identity
WHEN visual evidence is generated for CI or PR review
THEN every manifest entry uses the checked-out `git rev-parse HEAD` commit SHA, PR CI checks out the pull request head SHA, and evidence capture rejects placeholder or environment SHA values that differ from `HEAD`

#### Scenario: Evidence artifact closure
WHEN visual evidence is generated under `.codex/evidence/issue-176`
THEN the run cleans or rejects stale screenshots so uploaded PNG artifacts are exactly the manifest-listed screenshots

#### Scenario: CI and local evidence split
WHEN screenshot binaries are too volatile for git
THEN the repository documents local evidence paths and commands without requiring volatile screenshots to be committed

