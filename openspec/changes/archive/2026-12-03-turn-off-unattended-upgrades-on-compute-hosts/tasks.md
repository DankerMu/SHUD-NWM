# Tasks

## 1. Repository (implementer)

- [x] 1.1 `infra/systemd/compute-system/w3/etc/apt/apt.conf.d/99-nhms-no-unattended-upgrades` and the same path under `w2/`, byte-identical to the installed file (sha256 `83e06afa…2184f45f8`); one line each in `w3.sha256` and `w2.sha256`.
- [x] 1.2 `tests/test_compute_system_units_tracking.py`: the new path is in both hosts' expected sets; a test that the two copies are identical and, comment lines aside, hold the single line `APT::Periodic::Unattended-Upgrade "0";`, with a synthetic case that fails when a second setting is added.

## 2. Docs and spec (orchestrator)

- [x] 2.1 Runbook: tracked-file list updated; a section on manual package upgrades.
- [x] 2.2 Spec delta applied; Purpose of `compute-system-units-tracking` names the apt override.

## 3. Evidence floor

- [x] 3.1 `uv run pytest -q tests/test_compute_system_units_tracking.py tests/test_role_boundary_static.py` green; `uv run ruff check --no-cache .` clean; hard gate failing 0; `openspec validate --specs --strict --no-interactive` passes after archive.
- [x] 3.2 Host receipt on the issue: effective setting `"0"` on both hosts, file checksum equal to the tracked copy.
- [ ] 3.3 CI green.
- [ ] 3.4 After the first `apt-daily-upgrade` firing with the override in place (2026-12-04 06:17Z on `w2`, 06:40Z on `w3`): no package installed by it, `nfs-server.service` not restarted. Recorded on the issue.
