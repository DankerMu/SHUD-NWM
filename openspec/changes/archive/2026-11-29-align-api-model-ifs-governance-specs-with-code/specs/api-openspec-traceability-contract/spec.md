## REMOVED Requirements

### Requirement: M4 OpenSpec strict validation passes

**Reason**: The requirement and its scenario validate `m4-ifs-multi-source`, a change that was archived as
`openspec/changes/archive/2026-06-18-m4-ifs-multi-source`; the path `openspec/changes/m4-ifs-multi-source/`
no longer exists, so the command the scenario names cannot run and no gate runs it.

**Migration**: Nothing replaces it as a capability requirement. Parseable requirement headings are enforced
for every capability spec by the CI job `openspec-validate` (`.github/workflows/ci.yml`), which runs
`openspec validate --specs --strict --no-interactive`.

### Requirement: GitHub issues trace this remediation

**Reason**: The requirement describes how one finished remediation change recorded its Epic and child
issue links in its own `tasks.md`. That change is archived; the text states no behavior of the system and
no test or gate checks it.

**Migration**: Nothing replaces it. Issue and PR conventions for current work live in the repository
instructions (`AGENTS.md`, "Issue 驱动开发" and "PR 规范"), not in a capability spec.
