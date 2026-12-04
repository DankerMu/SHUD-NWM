# Turn automatic package upgrades off on the compute hosts

Issue #3517 (Epic #3217). Found during the #3359 cold-boot drill; owner decision 2026-12-03: turn unattended upgrades off on `w3` and `w2`, upgrades become a manual step.

## Why

Both compute hosts ran the distribution's unattended upgrades every morning. After an upgrade replaces a library, the services that had the old one loaded are restarted. On 2026-12-01 and 2026-12-02 that restarted `nfs-server.service` on `w3` (and twice on `w2` on 2026-12-02). On `w3` the restart took its dependants with it: `slurmd` was stopped and the runs workspace unmounted for about 45 seconds until `nhms-mounts-ensure` restored both, and an unmount of `/scratch/frd_muziyao` was attempted and failed only because the mount was busy. No job was running in either window. Each host exports storage the other mounts, and the scheduler, its journal, the production checkout and its Python environment live there. Slurm is a distribution package too, so a security update for it would restart the controller and the node daemons the same way.

## What changes

- A new tracked system-level file for both hosts: `/etc/apt/apt.conf.d/99-nhms-no-unattended-upgrades`, which sets `APT::Periodic::Unattended-Upgrade "0";`. It is a file of its own, read after the distribution's `20auto-upgrades`, so the distribution file is left as shipped and a reconfiguration that rewrites it does not turn upgrades back on. Copies under `infra/systemd/compute-system/<host>/`, a line in each `<host>.sha256`.
- The tracking test learns the new path for both hosts and checks that the two copies are identical and make that one setting only.
- Spec `compute-system-units-tracking`: the tracked-file requirement names the new path; a new requirement states that package upgrades on the compute hosts are manual, why, and how the override is layered.
- Runbook `docs/runbooks/w2-w3-compute-topology.md`: the tracked-file list, and a section on upgrading packages by hand (list first; NFS / Slurm / munge / kernel upgrades only with the scheduler timer stopped, no pass running and no NWM job queued; what to check afterwards).

## Already done on the hosts

The override was installed on both hosts on 2026-12-04T00:30Z (receipt on the issue): the next unattended run was six hours away. The tracked copies are byte-identical to what was installed (sha256 `83e06afa43706a194c32152f1c9b3cd9bd39b99e444609bc8def55b2184f45f8`). The production checkout on `w3` will list the file in its checksum list only after the next authorised deployment; until then `sha256sum -c` there does not cover it.

## Must preserve

- The seven tracked copies (four paths) and their seven checksum lines, byte for byte.
- The daily refresh of the package lists (`APT::Periodic::Update-Package-Lists`): untouched.
- No timer is stopped or masked and no distribution file is edited.

## Deviations from the issue

- The owner's decision note says the daily upgrade timer is disabled. It is left enabled: with the interval at `0` the distribution's daily script does not call `unattended-upgrade` (`/usr/lib/apt/apt.systemd.daily` checks the interval before the call), and leaving the distribution's units as shipped means one file is the whole change and removing it is the whole rollback. Evidence floor 3.4 checks the first firing.
- The issue's `Verification:` lists `unattended-upgrade --dry-run -d` and a needrestart configuration check. Both belonged to the options that keep automatic upgrades on (a package blacklist, a needrestart override); with upgrades off there is nothing for them to show. The effective setting and the first timer firing replace them.

## Out of scope

- needrestart's behaviour during a manual upgrade (it restarts services when run non-interactively): the runbook tells the operator how to run it in list-only mode; no host configuration for it.
- Any upgrade itself.

Fixture level: compact. Risk packs: `host-config-tracking`.
