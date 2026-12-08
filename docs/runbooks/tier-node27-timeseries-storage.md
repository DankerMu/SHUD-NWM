# Runbook: Tier Node-27 Timeseries Storage

Operation, rollback, and cadence rationale for the node-27 timeseries storage
tier — **hypertable compression (§4)** and **gated DB retention (§8)** —
delivered under `openspec/changes/tier-node27-timeseries-storage`, plus the
**write-path least-privilege roles (§9)** these lanes run as
(`openspec/changes/node27-write-path-roles`, #1774).

## Current PGDATA location (2026-11-05 rebuild)

The 14T `/dev/md0` volume formerly mounted at `/data/GHDC` is gone (disk
replaced 2026-11-05) and will not be reused. `/data/GHDC` is no longer a
mountpoint: it is a plain directory on the root LV `/`, holding only an 8K
residue directory `/data/GHDC/nhms-primary/pgdata`. The cluster was rebuilt by a
**fresh initdb, not a restore**; `nhms-db` (same timescaledb-ha pg15 image, same
`docker run` flags) now binds:

| Host | Container |
|---|---|
| `/home/nwm/nhms-primary/pgdata` | `/home/postgres/pgdata/data` (PGDATA) |
| `/home/nwm/nhms-tablespace-ghdc-stub` | `/home/postgres/pgdata/tablespaces/ghdc` (empty stub) |
| `/home/nwm/nhms-evidence` | `/var/lib/postgresql/evidence` |

Only `pg_default` and `pg_global` exist; there is no `ghdc` tablespace. The old
container is kept, exited with restart=no, as `nhms-db-lost14t-20261105`
(evidence only, not a rollback target). PGDATA now shares the `/home` LV with
temporary-test residue and other residual use: working-set capacity is still
judged against the device that actually holds PGDATA, and that device is now
`/home`. Capacity checks are `df -h / /home` plus `psql`. Every
`/data/GHDC/nhms-primary/pgdata` or `/data/GHDC/...` tablespace path below that
describes the live cluster is history from before 2026-11-05 (ADR 0002 Revision
2026-11-05).

## Current authority: selective-cold retirement and 2026-09-16 handoff

The #1891/#1895 selective-cold source retirement is implemented. Production
cold rollout is withdrawn: no new G1 retry, cold sample, install/movement
window or G0–G8 acceptance run is planned. Historical G0–G8 stay withdrawn,
never PASS. The archived retirement contract is
[`tasks.md`](../../openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md).
The archive/disposition record preserves the completed delivery ledger without
promoting cold requirements. GitHub records the actual issue-close events.

- **R1/R2 (completed):** transfer minimal PGDATA command/container/evidence,
  ordinary governance capacity sampling and genuinely retained manual/shared
  consumers to their actual owners; detach normal compression from the cold
  env, paired budgets and launcher while retaining safe inert parsing, bounded
  execution and lifecycle locking.
- **R3 (completed source closure):** delete cold-only runtime, old G0–G8
  wrappers, schemas/examples/tests, CI targets and cold SQL grant/audit after
  each affected consumer transfer. Leaving code dormant is not closure.
- **R4 (current authority):** correct active authority while preserving completed
  delivery and immutable evidence; withdraw old pending rollout, never mark it
  executed or promote its withdrawn cold ADDED specs into base authority.
- **R5.1 (completed):** isolated survivor verification. Source review:
  [`evidence/retirement-deletion-verification.json`](../../openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/evidence/retirement-deletion-verification.json).
- **R5.2 (committed 2026-09-16T04:07:55Z; observed 2026-09-16T04:08:38Z):**
  separately authorized effective-maintenance handoff. Receipt:
  [`evidence/retirement-effective-handoff.json`](../../openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/evidence/retirement-effective-handoff.json).
  Reviewed exact-driver SHA
  `08ae93d2613d5a84f58be887442eabb8a7f6bc7dd467140969efee6083009988`; four
  exact-driver seats CLEAN. This is not a live compression tick, v3 replay
  PASS, privilege revocation, or data deletion.

Observed live compression unit as of the #1895 handoff (do not delete these
paths). **2026-09-18 (#2285 / #2425, design D7):** #1895 is closed and its
fence tree at `95481481` never receives fixes, so the unit is to be rebound
(Stage B, after merge; procedure below) to the repo unit on `/home/nwm/NWM` (`WorkingDirectory` / `ExecStart*` under
`/home/nwm/NWM`, env `/home/nwm/NWM/infra/env/node27-timeseries-compression.env`
carried over from the fence env with `REPO_ROOT` rewritten to
`/home/nwm/NWM`). The live env's bound moved 4 → 2 on 2026-09-18 (stage A,
backup `…env.bak-bound4-20260918`). After the rebind the fence SOURCE, its
`.venv` and STATE below are **rollback inputs**, not the active deployment —
still retained, not deleted. Proof the rebind took: the next receipt's
`head_sha` equals `git -C /home/nwm/NWM rev-parse HEAD` and
`systemctl --user show -p DropInPaths` is empty.

- WorkingDirectory / ExecStart / ExecStartPre SOURCE
  `/home/nwm/NWM-maintenance-reviewed-95481481` (including its `.venv`)
- private live env
  `/home/nwm/.local/state/issue1895-maintenance-retirement-95481481/config/node27-timeseries-compression.env`
- wrapper 3900 s, wall 3941 s, statement 3600000 ms, bound 4 (2 since
  2026-09-18), lag 172800 s
- original timer active/enabled baseline and compression deadline preserved
- 92 protected identities unchanged
- installed replay unit `absent-approved`; old cold env archived privately
- source/templates and all private replay env/plan/ledger/terminal/consumed-finalizer/recovery evidence retained

SOURCE, `.venv`, STATE/config and private replay/rollback archives were the
active deployment at the #1895 handoff, stay active until the D7 rebind and
are rollback and recovery inputs after it, not disposable test evidence. Do
not clean them. Governance and retention units were not rebound; business checkout SHA
`415cbd1e` is unchanged. No maintenance service was started by this handoff;
no DB/schema/role change, `REVOKE`, `DROP`, tablespace/data deletion, or
PGDATA/evidence/container-mount deletion is claimed. Unexpected leftover
cold catalog/bind state still requires stop/preserve and a separately
approved safe disposition.

**Rebind to the repo unit (design D7, #2285).** As `nwm` on node-27, after
`git pull --ff-only` in `/home/nwm/NWM`. Never print env values (no `cat` of
either env file).

```bash
FENCE_ENV=/home/nwm/.local/state/issue1895-maintenance-retirement-95481481/config/node27-timeseries-compression.env
REPO_ENV=/home/nwm/NWM/infra/env/node27-timeseries-compression.env
```

1. `systemctl --user stop nhms-node27-timeseries-compression.timer`, then
   `systemctl --user is-active nhms-node27-timeseries-compression.service`
   must not print `active` or `activating` (a run in progress: wait for it to end).
2. `cp -p "$REPO_ENV" "$REPO_ENV.bak-pre-rebind-$(date -u +%Y%m%d)"`.
3. `install -m 0600 "$FENCE_ENV" "$REPO_ENV"`.
4. `sed -i 's#^NODE27_TIMESERIES_COMPRESSION_REPO_ROOT=.*#NODE27_TIMESERIES_COMPRESSION_REPO_ROOT=/home/nwm/NWM#' "$REPO_ENV"`.
5. Each of these must print `1`; anything else: stop, restore the step-2
   backup and restart the timer. The unit's `ExecStartPre` `--check` returns
   before it resolves the runner root, so it cannot catch a fence `REPO_ROOT`.

   ```bash
   grep -c '^NODE27_TIMESERIES_COMPRESSION_REPO_ROOT=/home/nwm/NWM$' "$REPO_ENV"
   grep -c '^NODE27_TIMESERIES_COMPRESSION_PER_TICK_BOUND=3$' "$REPO_ENV"
   grep -c '^NODE27_TIMESERIES_COMPRESSION_RECEIPT_PATH=/home/nwm/NWM/.nhms-issue1069-live/scheduled-receipt.json$' "$REPO_ENV"
   grep -c '^NODE27_TIMESERIES_COMPRESSION_LOCK_PATH=/home/nwm/NWM/.nhms-issue1069-live/compression.lock$' "$REPO_ENV"
   ```

6. Budget preflight with the repo code against the new env, rc 0:
   `/home/nwm/NWM/.venv/bin/python /home/nwm/NWM/scripts/node27_timeseries_budget_preflight.py --compression-env "$REPO_ENV" --check`.
7. `install -m 0644 /home/nwm/NWM/infra/systemd/nhms-node27-timeseries-compression.service ~/.config/systemd/user/`
   and `systemctl --user daemon-reload`.
8. `diff ~/.config/systemd/user/nhms-node27-timeseries-compression.service /home/nwm/NWM/infra/systemd/nhms-node27-timeseries-compression.service`
   prints nothing, and
   `systemctl --user show -p DropInPaths nhms-node27-timeseries-compression.service`
   prints an empty `DropInPaths=`.
9. `git -C /home/nwm/NWM diff --quiet HEAD --; echo $?` must print `0`: the enforce runner refuses a
   checkout whose tracked files differ from HEAD (`freeze_head`, rc 1), so after the rebind no tracked
   edit may be left in `/home/nwm/NWM` (keep receipts under `/home/nwm/tmp/`).
10. `systemctl --user start nhms-node27-timeseries-compression.timer`. Proof
   after the next run: the receipt's `head_sha`
   (`jq -r .head_sha /home/nwm/NWM/.nhms-issue1069-live/scheduled-receipt.json`)
   equals `git -C /home/nwm/NWM rev-parse HEAD`. A receipt with `outcome` `failed` and
   `failure.stage` `freeze_head` means the checkout was dirty. Restarting the timer after a
   missed 04:25Z elapse fires a `Persistent=` catch-up run immediately, so do
   step 10 only when a run started now ends before the 06:36Z retention tick
   (start by 05:30Z, the 3941 s wall) or after that retention tick has finished.

Rollback: `install -m 0644` the pre-rebind unit kept at
`/home/nwm/NWM/docs/runbooks/receipts/2026-09-18-issue-2285-2425-2360-service-restore/stage-a/before/nhms-node27-timeseries-compression.service`
into `~/.config/systemd/user/`, `systemctl --user daemon-reload`, restart the
timer. The rebind does not touch the fence env, so rollback needs no env
restore.

Cold samples, I9, I8, issues #2162 and #2017 are not blanket retirement
dependencies. Existing PGDATA, compression, retention, readonly/display,
capacity, upgrade and recovery duties remain with their owners; no new
comprehensive storage/display acceptance project or RPO/RTO gate is created.
The completed #1370 archive retirement below is a different history.

## Retirement record: the cold archive lane is gone (2026-08-11)

This runbook was originally written for a hot/cold tiering design whose cold
side was a product-archive mover, a storage-inventory audit, a DB-export
salvage exporter and a quarterly rebuild drill. After the `/dev/md0`
double-disk failure that tier was **permanently retired**:
[`docs/adr/0002-node27-timeseries-hot-cold-tiering.md`](../adr/0002-node27-timeseries-hot-cold-tiering.md)
**Revision 2026-08-11** records the decision, and #1370 deleted the four
runners, their wrappers, systemd units, env templates and schemas from the
repository.

What that means for an operator today:

- Those sections are **removed from this runbook**, not merely marked stale.
  Their last committed text is recoverable from git history
  (`git log -p -- docs/runbooks/tier-node27-timeseries-storage.md`); nothing
  in it is runnable any more, because the scripts it drove no longer exist.
- Retention runs with **no archive backstop**: `drop_chunks` is irreversible
  and there is no restore lane. The runner accepts exactly one archive-gate
  value — `NODE27_TIMESERIES_RETENTION_ARCHIVE_GATE=disabled` — and refuses
  everything else with `RETENTION_CONFIG_INVALID` (§8).
- The receipts the retired lanes produced stay committed under
  `docs/runbooks/receipts/tier-node27-timeseries-storage/**` as immutable
  historical evidence. Read them as history; none can be regenerated.
- **Section numbers are deliberately non-contiguous** (§4 is followed by §8).
  The surviving numbers are load-bearing: §8.x anchors are cited by the
  retention runner's tests, its env template and the ADR, so the retired §3
  and §7 slots stay empty rather than being reused.

Current policy (effective 2026-07-21; window amended 2026-11-09 by #3106):
DB retention uses a 30-day eligibility window. The code default
(`DEFAULT_RETENTION_WINDOW_DAYS`), the committed env template
(`NODE27_TIMESERIES_RETENTION_WINDOW_DAYS=30`) and node-27's live env all
hold 30 since 2026-11-09 (the template/default was 14 and the live value 21
before that). The value that actually runs is still whatever the machine's
env file holds: read the live value on the box before quoting a day count
anywhere (§8.1 step 2 shows the grep). node-27's retention timer was disabled
from the 2026-11-05 disk-swap rebuild until #3106 re-enabled it on
2026-11-09. Compression runs earlier: the live lag is
`NODE27_TIMESERIES_COMPRESSION_LAG_SECONDS=172800` (2 days; the 7-day value
quoted in older sections is historical — read the live env). Both ages are measured from
the latest forecast cycle accepted by the node-27 display catalog, not from
the server wall clock. The historical 30/45-day receipts in the committed
evidence tree are audit evidence only, not commands for new runs.

The shared business-time watermark is the UTC result of `MAX(cycle_time)` over
`hydro.hydro_run` forecast rows in `succeeded`, `parsed`, or `published` state.
Every lifecycle runner opens a bounded read-only query before selection and
fails closed when that watermark is absent or unreadable; it MUST NOT fall back
to `datetime.now()`. Wall time remains the receipt generation/freshness clock.
For example, with display watermark `2026-07-11T12:00:00Z`, compression cutoff
is `2026-07-04T12:00:00Z` and DB-retention cutoff is `2026-06-27T12:00:00Z`
even if the host date is later.

- Design record: `openspec/changes/tier-node27-timeseries-storage/design.md`
  (frozen; its cold-tier fixtures describe the retired lane)
- Architecture record: `docs/adr/0002-node27-timeseries-hot-cold-tiering.md`
- Display carve-out (ADR 0001): [`docs/adr/0001-station-forcing-history-api-boundary.md`](../adr/0001-station-forcing-history-api-boundary.md)

## Three-day chunk geometry (#2210; requires migration rollout)

**River half superseded 2026-09-19; forcing half transitional (see the end of
this paragraph).** `000058`'s
3-day interval was set on the *then-canonical, text-identity*
`hydro.river_timeseries` — the table `000059` renamed to
`hydro.river_timeseries_legacy` and `000060` dropped on 2026-09-19 (receipt
[`receipts/2026-09-19-i9-contract-window/README.md`](../../openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-09-19-i9-contract-window/README.md);
see "legacy store" in `openspec/glossary.md`).
The live river store is the narrow table created by `000059` with
`chunk_time_interval => interval '1 day'` (`000059:28-30`), measured after the
contract window at **1 day**, 30 chunks, oldest `range_start`
`2026-08-27T00:00Z`, newest `range_end` `2026-09-26T00:00Z`, 10 compressed.
**Do not read 3 days (or 7) as current river geometry.**
**Forcing half transitional since 2026-09-20.** `000061` renamed the
text-identity `met.forcing_station_timeseries` to
`met.forcing_station_timeseries_legacy` and created the narrow table under the
canonical name with a **1-day** interval (`000061:255-257`). The 3-day geometry
below therefore describes the `_legacy` sibling only, and only until the forcing
contract dropped it: migration `000066`, **executed 2026-11-06** — see §4.12. Do not
read 3 days as the narrow forcing store's geometry.

Migration `000058_hot_timeseries_chunk_interval_3d.sql` sets the interval for
**new** chunks of `hydro.river_timeseries` and `met.forcing_station_timeseries`
to 3 days. It does not change `met.best_available_selection`, existing chunk
ranges, stored rows, compression settings, or DB retention. Applying it twice
is safe; it does not split or rewrite existing 7-day chunks or reclaim their
space.

The matching display change limits historical lookback to 3 days while future
forecasts remain 7 days / 168 hours. Display lookback is not data retention:
existing history is not deleted. Compression lag remains operator-configured;
the node-27 observation on 2026-09-09 was `172800` seconds (2 days), unchanged
by this migration.

Do not infer deployed chunk geometry from the migration file. Check
`timescaledb_information.dimensions` and `timescaledb_information.chunks`
after the approved rollout: mixed old 7-day and new 3-day chunks are expected.
Rollback can restore a 7-day interval for future chunk creation, but it does
not resize the 3-day chunks already created.

## Recorded exception (2026-08-06): historical `ghdc` (retired; do not recreate)

This section is immutable history plus current policy. Runnable
`CREATE TABLESPACE ghdc`, relocate, rsync, and mount instructions were
removed; git history preserves them. Do not recreate `ghdc`.

**Current live fact:** hot storage is `pg_default` on
`/home/nwm/nhms-primary/pgdata` (host; container bind `/home/postgres/pgdata/data`)
since the 2026-11-05 fresh-initdb rebuild; no `ghdc` tablespace exists (the
container keeps an empty stub bind, see "Current PGDATA location" above).
The #1891/#1895 selective-cold source retirement is implemented: no current
repository command, env template, receipt schema, or role grant activates it.
R5.2 committed the 2026-09-16 effective-maintenance handoff; it does not
authorize live `REVOKE`, `DROP`, or tablespace/data deletion. A PGDATA-only
backup is incomplete once any `pg_tblspc` target exists.

**Past-tense facts (2026-08-06 overflow, now retired):** a tablespace named
`ghdc` was created at host `/data/GHDC/nwm-archive/nhms-tablespace`,
container `/home/postgres/pgdata/tablespaces/ghdc`, on `/dev/md0`. It
held `hydro.river_timeseries` chunks `_hyper_3_10_chunk` and
`_hyper_3_14_chunk`, `met.forcing_station_timeseries` chunks
`_hyper_1_12_chunk` and `_hyper_1_13_chunk`, and their indexes. That
placement was a decompression-overflow exception, not the #1891 successor.

**Current policy:** leftover `ghdc` catalog/bind residue is not a live
cold-residency target and is not authorization to recreate it. Operators
must not attach `ghdc` or `nhms_cold` to a business hypertable, and must not
use `[UU]` alone as hardware admission evidence. Any separately approved
storage/recovery operation retains fresh root mdadm and both-member SMART guards;
these guards are not authorization to install selective cold.

## Install (node-27, `nwm` user)

All operations run as the `nwm` user under systemd `--user`. Do NOT install
system-level (root) units for this tier. Two lanes remain installable:

- terminal-chunk compression — §4 (§4.0 covers the controlled first run);
- gated DB retention — §8.1.

Each owns its env file, log directory and unit pair, so there is no shared
install step left. The retired archive lane's install and operation procedure
was deleted with the lane (retirement record at the top of this runbook); its
units, wrappers and env templates no longer exist in the repository, and
node-27 cleanup of any leftover installed units is the one-off step recorded
in #1370's live evidence, not a recurring procedure.

## Historical #1894 cold-tablespace installation and governance contract

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority); openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/evidence/retirement-effective-handoff.json
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-16
- archive_scope: section, including installation/rollback/governance details and oracle subsection
- retained_for: historical installation contract and safety rationale; no install, oracle, or rollout authorization

The source installer, probe, receipt schemas, CLI wrappers, and role grant/audit
were retired from the repository. The preserved material below records the
original safety boundary only and MUST NOT be used as a runnable procedure.
It neither authorizes node-27 mutation nor establishes effective deployment,
writer quiescence, migration, performance proof, or an archive decision.

The fixed identities are `nhms_cold`, host
`/data/GHDC/nhms-cold-tablespace`, container
`/home/postgres/pgdata/tablespaces/nhms_cold`, and production container `nhms-db`.
The installer is dry-run by default. Enforce requires fresh root-owned, descriptor-bound
`mdadm --detail` evidence for exactly two active members, descriptor-bound SMART PASS
for each parsed member, complete backup inventory for PGDATA **and every external
`pg_tblspc` target**, explicit capacity plus rollback headroom, and an empty non-symlink
path with exact owner/mode/mount/device identity. `[UU]`, a payload claim of root,
a successful mount, or PGDATA-only backup is not sufficient.

A complete matching topology reports `already_ready` with no writes. Any catalog/bind/
path partial, drift, dangling `pg_tblspc`, stale stopped-container mount, capacity shortfall
or uncertain identity reports a schema-valid NO-GO and replaces a stale success receipt.
No install step attaches `nhms_cold` to a hypertable; new chunks remain `pg_default`.

Governance samples `/home` and `/data/GHDC` inside one recorded interval, retaining
individual observation time and filesystem identity. It separately records total/free/used,
PGDATA bytes, `nhms_cold` relation bytes, object-store bytes and residual shared use.
Residual is `filesystem used - non-overlapping known categories`; it never recursively
walks the shared `/data/GHDC` root and never clamps negative/overlapping residual to zero.
Its strict mode-0600 receipt reports healthy, drift or refusal with health/backup/catalog/
mount evidence but no credential, raw environment value or signed URL.

Rollback restores the renamed exact prior container and removes only installer-owned,
unreferenced state. A path remains untouched when a catalog dependency, `pg_tblspc`, current
or stopped bind, nonempty directory, or identity uncertainty remains. This prevents empty
path shadowing over live data. The installer writes a private mode-0600 recovery authority
before the first host/container mutation, advances it after path creation, stop, rename,
replacement creation and DDL, then publishes a public terminal receipt before durable
authority removal. A new process dry-run reports `recovery_required`; enforce re-inspects
catalog/path/current and stopped containers. It either proves the expected complete target
and removes the authority, or restores only an owned incomplete target. Mixed/drifted or
referenced topology keeps the authority and remains NO-GO.

Issue #1894 never stops these production writers. #1895 must first drain and observe inactive
`nhms-node27-autopipe.{service,timer}`, `nhms-node27-timeseries-compression.{service,timer}`
and `nhms-node27-timeseries-retention.{service,timer}`. The same fresh check repeats before
rollback. After restoration, fresh inspect must prove the prior config, no cold bind, catalog
state and path references before restoring original timer enablement. Governance has no
shared-root walk: one audit interval samples `/home` and `/data/GHDC`, carries descriptor
identities for RAID/SMART/backup, discovers all external `pg_tblspc` targets for backup scope,
and binds optional prior receipt trend by no-follow mode-0600 identity.

### Disposable installer oracle prerequisite

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: historical cold installer oracle; not a current prerequisite or execution instruction

Issue #1894 的 Docker oracle 只可在 node-27 的 disposable root 执行，绝不允许 live
`nhms-db`、`nhms-db-before`、55432、`/data/GHDC`、`/home/nwm/NWM` 或
`/data/GHDC/nhms-primary/pgdata` 或保留旧副本 `/home/nwm/nhms-pgdata`。先确认该 root/container/prior/port 都是唯一的 #1894 ownership
identity（port 由内核临时分配，且永不为 55432）。先从 exact-SHA image 量测默认 `postgres`
uid/gid，不得以 `999` 或 `1000` 代替该量测；该对只是 image identity evidence。synthetic container `--user`、
host PGDATA 与 cold path owner 必须等于已证明的 host observer effective uid/gid，且 exact image 必须能以该
numeric identity 运行；不得把 image default 当成 runtime owner。root capability 可用 `sudo -n`；若不可用，才可由 exact-SHA
image 的 isolated `--user 0:0` helper fallback。fallback 仅有一个 owned-root → `/nhms-owned` RW bind、唯一
ownership-prefixed helper name 与 `--network none`，不得有 port、live path、Docker socket 或 checkout bind；image
内不执行项目 Python，宿主 Python 只 render owned-root 内文件，image root 只 seal。它写入 root-owned、reader
group 可读的 mode-0640 synthetic mdadm、双 SMART PASS 和 backup evidence（production parser 的 uid 0 /
descriptor / command / hostname / subject 检查不降低）。cleanup 先证明 current/prior/helper absence 和 port free，
只删 `pgdata`、`cold`、`evidence`、`receipts`、`postgres.env`；未知 child 必须拒绝，宿主只移除已空 root。然后仅运行：

```bash
NHMS_RUN_NODE27_DOCKER=1 uv run pytest -q -m 'integration and timescaledb_210 and node27_docker' tests/test_node27_cold_tablespace_integration.py
```

这不是 #1895 live rollout 授权，也不声明 node-27 remote PASS。若 sudo 与 exact-image root fallback 均不可用，
测试必须在 Docker mutation 前给出可行动 skip/fail；不能用 `expected_uid=os.getuid()` 或任意 identity override 替代。

## #2240 whole-PGDATA relocation (tooling; separate human-gated cutover)

**Historical #2240 activation context, not a new migration instruction.** The
then-source was `/home/nwm/nhms-pgdata`, bound to `/home/postgres/pgdata/data` in
`nhms-db`; the #2240 target was `/data/GHDC/nhms-primary/pgdata`, live from that
cutover until the 14T volume was lost. **2026-11-05:** that volume is retired and
the cluster was rebuilt by fresh initdb at `/home/nwm/nhms-primary/pgdata`, so
this procedure has no live source/target pair; `scripts/node27_pgdata_migrate.py`'s
production identity gate (source `/home/nwm/nhms-pgdata`, target under
`/data/GHDC`) no longer matches node-27. Do not repeat the relocation. Since #3059 the CLI enforces this: without
`--disposable-root`, `plan` reports `production PGDATA relocation is retired ...` as its only blocker (read-only, exit 0)
and every mutating action exits 2 with that reason before the lifecycle lock; only disposable mechanics remain runnable.
The commands below are history until the tool is re-contracted. This source correction claims neither deployment
of #2273 nor production PASS. The image observed for that migration was
`sha256:ad39c4fbc5c44557db1e16af10ec11e3ab12d0a472374f39aaba06ad9ca2640e`
(PostgreSQL 15.2 / TimescaleDB 2.10.2). The actual hostname observed for this
window is `ghdc` (node-27 is the deployment label). Production Docker
`Config.User` and PGDATA owner were both **1005:1005**, with PGDATA mode 0700;
the operator UID was 1005. The image's OS `postgres` account is **1000:1000**,
not the production runtime identity. Re-measure all identities for a new
window; neither pair is a permanent default. The database administrator is
`nhms`, not the image OS account.
The actual application remains OLD `5a86841c` at
`/home/nwm/NWM-reslice-original-5a86841c`. An isolated new-tooling checkout
must never become the application runtime, change an image, run migrations,
or replace the existing `60` runtime-pin dropins.
The 2026-09-11 read-only check also found this OLD runtime directory at mode
0775, owned by 1005:1005. That does not satisfy the tooling's runtime-directory
admission rule prohibiting group/other write access. A later approved window
must have the owner inspect shared use and resolve this permission prerequisite
without changing application code/version or runtime pins. This PR does not
chmod the runtime or replace it with a tooling checkout; do not assume current
runtime admission is already green.

The deployed OLD checkout also has an untracked `.venv` directory symlink to
the shared environment. Runtime fingerprinting records that conventional
environment link's literal destination, no-follow link identity and direct
target-directory identity separately from application files. Retargeting or
replacing the link/target, or changing target owner/mode, invalidates the frozen
identity. Tracked `.venv` links, ordinary code symlinks, dangling/file targets
and indirect target-path symlinks still refuse. Do not remove the live environment,
change Git excludes to hide it, or disable filesystem checks to clear admission.
This is environment-location identity, not an installed-package integrity claim;
package contents remain outside the fingerprint as for an ignored `.venv/`
directory. Do not install or rebuild the shared environment during the window.

Issues #1891/#1895 exclude **entire PGDATA** relocation and now require selective-cold
code retirement. The withdrawn cold rollout below does not authorize this procedure.
Do not execute its G0–G8 installation/move sequence for #2240, add a cold bind,
enable cold residency, or revive the retired archive. The historically failed RAID is no
longer mounted: the 14T `/dev/md0` was removed on 2026-11-05 and is not to be reused.

### A. Review and isolated proof, before a production window

Local changes travel through a reviewed commit on GitHub to a separate
exact-SHA checkout on node-27. Never edit product code remotely or switch the
active checkout. Main records the SHA, commands, exit status and real output.
PR merge requires human approval; merge itself is not cutover approval.
On node-27 first inspect `df -h / /home /data/GHDC`, create/inspect
`/home/nwm/tmp`, and export `TMPDIR=/home/nwm/tmp` before pytest. Do not fill `/`.
From the isolated checkout (not the OLD application), run:

```bash
export TMPDIR=/home/nwm/tmp
export PATH="$HOME/.local/bin:$PATH"
export UV_PROJECT_ENVIRONMENT=/home/nwm/NWM/.venv
export PYTHONPATH="$(pwd -P)"
uv run --no-sync python scripts/node27_pgdata_migrate.py --help
uv run --no-sync pytest -q tests/test_node27_resource_governance.py tests/test_node27_pgdata_*.py
NHMS_RUN_NODE27_DOCKER=1 uv run --no-sync pytest -q \
  -m 'integration and timescaledb_210 and node27_docker' tests/test_node27_pgdata_*.py
```

The opt-in is `NHMS_RUN_NODE27_DOCKER=1`, not a production permission flag.
The oracle must use unique owned containers/paths and ephemeral nonproduction
ports, the exact native image and measured numeric ownership. `--disposable-root`
is only for that isolated oracle, never for production admission. Hardware in
that mode is not applicable, **not RAID PASS**. Prove full warm/compressed
rows, roles and metadata; no-mutation plan; partial/dirty/tampered-copy refusal;
bind-only activation; fresh-process restoration after interruption; real
business-credential rejection despite explicit read-write intent; and refusal
of stale rollback after durable release, including partial release. An image
primitive experiment alone is not CLI/state/oracle proof. No isolated result
proves live C1–C4, HDD latency, ingest, or backup/disposal readiness.

PGDATA command, exact-container and hardware-evidence coverage now lives in
`test_node27_pgdata_command.py`, `test_node27_pgdata_container.py` and
`test_node27_pgdata_evidence.py`, included by the commands above. Still-live cold
callers consume those PGDATA owners directly and retain separate cold behavior
tests; that does not authorize the withdrawn G0–G8 rollout. Ordinary capacity
coverage remains with resource governance pending its separate R1 transfer.

### B. Later approved window: fresh admission and baseline

The separately signed window must name the exact tooling SHA, source, new
target, private durable workspace, capacity/reserve policy, backup/recovery
evidence and responsible operator. The full-copy outage has **no promised
duration**: the image has no rsync. Offline `cp -a` preserves numeric owner,
mode and hardlinks; `sync -f` plus deterministic streamed GNU tar/SHA256
verification covers the entire stopped tree. There is no online precopy,
logical export/reload, or index rebuild.

The user-owned **CAPACITY HOLD is not migration-owned**:
`/home/nwm/.local/state/nhms-pgdata-pr-2240-capacity-hold/state.json` is its
authority. Autopipe/download service+timer have
`91-nhms-pgdata-pr-2240-capacity-hold.conf` and are inactive.
`resume-approved` must remain absent. Display is active on OLD; the other
five timers were active. Freeze the freshly observed state, not a desired
all-active state. Never remove this hold, its files or the `60` pins during
prepare, rollback, release, test cleanup or PR completion. Controlled ingest
and a natural tick remain blocked until the hold owner separately authorizes
them; inability to complete those gates is **pending**, not acceptance.

This hold is current operator-owned state, not a permanent CLI prerequisite.
If a later window has a different separately authorized hold state, freeze
that fresh state rather than manufacturing this historical hold.

The #2240 target was **`/data/GHDC/nhms-primary/pgdata`** (superseded 2026-11-05;
see "Current PGDATA location" at the top).
The following records the #2240 fresh-target provisioning rules, not work to
repeat on the migrated target: `/data/GHDC` was root-owned `0:0`, mode 0755,
not an admissible operator-owned immediate parent. Before that separately approved
window, a separately authorized root operator had to provision **only the fresh
private parent `/data/GHDC/nhms-primary`**, mode 0700, owned by the freshly
measured migration operator UID/GID. The `pgdata` child must remain absent
for CLI creation. Root must first prove the parent path absent (including
symlinks); any preexisting path requires refusal and separate ownership/use
review, not adoption or repair by this procedure. Do not run `install -d` or
`chown` over an unknown existing directory, chown the RAID root, bind the
whole RAID root read-write, or add automatic root setup to the CLI. **Do not
provision production now.** The CLI's strict operator-owned immediate-parent
rule remains unchanged. An explicitly approved other target remains valid
when it satisfies the same path, owner, device and capacity admission rules.

Use a private maintenance shell without `set -x`. Supply values from the
approved window, not example budgets; all DSNs and raw inspect stay private.
Create a fresh, canonical, no-symlink, operator-owned mode-0700 workspace on
durable disk before CLI admission, never `/tmp`, `/run` or tmpfs. Do not reuse
an existing directory for a new window or overwrite its evidence. The lifecycle lock
`/tmp/nhms-node27-timeseries-lifecycle.lock` is exclusion, not the journal.

```bash
set -euo pipefail
set -o noclobber
umask 077
export TMPDIR=/home/nwm/tmp
export PATH="$HOME/.local/bin:$PATH"
export UV_PROJECT_ENVIRONMENT=/home/nwm/NWM/.venv
read -r -p 'Approved isolated tooling checkout: ' TOOLING
read -r -p 'Approved durable workspace (absolute): ' WORKSPACE
read -r -p 'Approved new target (absolute): ' TARGET
read -r -p 'Explicitly approved positive reserve bytes: ' RESERVE
read -r -p 'Private reader DSN file: ' READER_DSN_FILE
read -r -p 'Private writer DSN file: ' WRITER_DSN_FILE
read -r -p 'Fresh root mdadm envelope: ' MDADM
read -r -p 'First observed active member device: ' MEMBER_A
read -r -p 'Its fresh root SMART envelope: ' SMART_A
read -r -p 'Second observed active member device: ' MEMBER_B
read -r -p 'Its fresh root SMART envelope: ' SMART_B
test "$TOOLING" != /home/nwm/NWM-reslice-original-5a86841c
test "$TOOLING" != /home/nwm/NWM
cd "$TOOLING"
export PYTHONPATH="$(pwd -P)"
export WORKSPACE
uv run --no-sync python - <<'PY'
import os
from pathlib import Path
import stat

path = Path(os.environ["WORKSPACE"])
assert path.is_absolute() and str(path) == os.environ["WORKSPACE"]
assert path == path.resolve(strict=False), "workspace or parent is a symlink/noncanonical"
assert not path.exists() and not path.is_symlink(), "new window requires a fresh workspace"
parent = path.parent.stat()
assert parent.st_uid == os.getuid() and not stat.S_IMODE(parent.st_mode) & 0o022
path.mkdir(mode=0o700)
info = path.lstat()
assert stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
assert stat.S_IMODE(info.st_mode) == 0o700
PY
findmnt -T "$WORKSPACE"
df -h / /home /data/GHDC
test ! -e /home/nwm/.local/state/nhms-pgdata-pr-2240-capacity-hold/resume-approved
docker inspect nhms-db > "$WORKSPACE/source-inspect.json"
systemctl --user show 'nhms-node27-*.service' 'nhms-node27-*.timer' nhms-display-api.service \
  -p Id -p ActiveState -p SubState -p UnitFileState -p FragmentPath -p DropInPaths \
  > "$WORKSPACE/units-before.txt"
docker exec nhms-db stat -c '%u:%g %a' /home/postgres/pgdata/data \
  > "$WORKSPACE/ownership-before.txt"
docker exec nhms-db psql -X -U nhms -d nhms -Atc \
  "SELECT spcname, pg_tablespace_location(oid) FROM pg_tablespace ORDER BY spcname" \
  > "$WORKSPACE/tablespaces-before.txt"
```

Fresh root evidence uses existing schema `1.0` envelopes: `captured_at` UTC,
actual hostname (currently `ghdc`, not the deployment label `node-27`),
`command: {"argv": [...]}`, `subject`, and raw `output`.
Commands must be `/usr/sbin/mdadm --detail /dev/md0` (subject
`{"array_device":"/dev/md0"}`) and `/usr/sbin/smartctl -H DEVICE`
(subject `{"device":"DEVICE"}`) for each of the **two parsed active members**.
Capture using root execution and hand off root-owned regular no-follow files,
mode 0600 or approved reader-group 0640, in a protected directory. Reuse the
G2 envelope format below, **not its cold-install or backup coverage claims**.
The relocation parser's maximum age is 24 hours; this procedure requires a
fresh capture for the window and renewed evidence if it expires. A root
operator must supply it if `sudo -n` is unavailable (as currently observed);
never convert that lack of capability into PASS, use a synthetic production
envelope, or substitute `/proc/mdstat [UU]`. Degraded/rebuilding/unknown
health ends the window.

Independently establish backup completeness, age, recoverability and failure
domain before prepare. Record the backup identifier and restore-drill evidence
privately. The CLI hardware flags do **not** assert backup readiness. A copy on
the same RAID is not an independent backup. Recheck all `pg_tblspc`, WAL and
configuration paths: only `pg_default`/`pg_global` were observed previously;
any uncovered external dependency requires refusal, not an improvised copy.
Require enough target free space for the entire measured source plus an
**explicitly approved positive reserve** on the first prepare, while retaining
the old directory. Missing or zero reserve is not approval; no example or
invented 100 GiB budget substitutes for a measured, approved value. No recursive
`du` of shared `/data/GHDC`, no counting the old bytes as already freed.

Capture baseline business content and identical representative SQL/API/browser
requests before stopping anything: latest-product identity/coverage, GFS and IFS
forcing, river click/valid-times, compression/catalog/roles/migration metadata.
Use [Retained PGDATA and display workloads](#retained-pgdata-and-display-workloads)
and the independent bringup C1–C4 owners, preserving the OLD runtime and actual
deployed endpoints; never run withdrawn G7 installation/wrappers. Record one
warm-up plus 20 measurements per same
query/request/click, plans/buffers, timestamps and content digests. SQL P95
must be <=300 ms and buffers <=5000; local API P95 <=500 ms; browser click
P95 <2 s. Missing real-browser capability is a pending gate, not an API proxy.

### C. Manually advance the closed state machine

From that maintenance shell build the initial command once:

```bash
MIGRATE=(uv run --no-sync python scripts/node27_pgdata_migrate.py)
ADMISSION=(--workspace "$WORKSPACE" --source-container nhms-db \
  --source-pgdata /home/nwm/nhms-pgdata --target-pgdata "$TARGET" \
  --reserve-bytes "$RESERVE" --mdadm-evidence "$MDADM" \
  --smart-evidence "$MEMBER_A=$SMART_A" --smart-evidence "$MEMBER_B=$SMART_B" \
  --database nhms --admin-role nhms \
  --reader-dsn-file "$READER_DSN_FILE" --writer-dsn-file "$WRITER_DSN_FILE" \
  --drain-timeout 900)
"${MIGRATE[@]}" "${ADMISSION[@]}"
```

Default `plan` is read-only; inspect blockers and observations, never infer
approval from a previous receipt. DSN files must be owner-private mode 0600;
each contains one raw PostgreSQL DSN (URI or libpq connection string), not a
shell `.env` assignment, JSON, or an exported `DATABASE_URL=` line. Bind the
single local host, port, database, user and password explicitly; never source
these files. The production maintenance **database role is `nhms`**, distinct
from the image's OS user `postgres` and its measured numeric UID/GID;
use real `nhms_display_ro` and `nhms_ingest_rw` credentials, not administrator
credentials masquerading as a writer. Their endpoint/role is frozen and
authenticated against the source before shutdown. Resolve every blocker and
obtain the window's human GO before the first mutation:

```bash
"${MIGRATE[@]}" "${ADMISSION[@]}" --action prepare --enforce
"${MIGRATE[@]}" --workspace "$WORKSPACE" --action plan
```

Read-only admission distinguishes business-write capabilities from proven
trusted platform facilities. The observed `pg_catalog.pg_settings` view UPDATE
allows public session GUC changes, not application-table writes. The three
observed executable SECURITY DEFINER routines are stock extension-owned
PostGIS 3.3.2 C STABLE estimated-spatial-extent overloads from
`$libdir/postgis-3`, with installed comments identifying that purpose.
Do not revoke legitimate platform rights to make the proof pass. Equally,
neither a familiar function name nor an extension label alone justifies
waiving unsafe or unknown SECURITY DEFINER capabilities: their provenance and
read-only purpose must be established, and application writes, privileged
membership, schema/database CREATE or unproved capabilities still refuse.

Only a completed `prepared` permits `copy`. Prepare journals intent before
side effects, freezes original Docker **ID**, config/image/path/restart
identity and actual units, disables original auto-restart, persistently
fences writers, drains in-flight work and cleanly stops PostgreSQL. It covers
service/timer pairs for autopipe, download, frontier-alert, raw-retention,
resource-governance, timeseries-compression and timeseries-retention, plus
compression-replay service and display. Missing units stay absent; unknown
writers or incompatible cold residency refuse. A timeout/interruption is not
permission to replay prepare or kill a writer and declare a clean copy.
An activating/deactivating display service is not a stable restoration
baseline: preparation refuses it before mutation. Let the display transition
settle, then obtain a fresh plan; do not reset an existing failure or treat a
starting display as intentionally inactive. Running oneshots still drain
normally and are not replayed.

The native `systemctl show ExecStart` value also contains execution timestamps,
PID and exit results. These observations change when an owned service stops or
completes; they are not command configuration. The journal retains the raw
observation, while configuration verification compares the executable, complete
argument text and `ignore_errors` prefix without the trailing native execution
result. Unit/dropin bytes, environment files and runtime identity remain checked.
Interrupted preparation uses the same journal for rollback; never rewrite its
frozen observations to make a raw status comparison pass.

For the fixed `nhms-node27-*.service` wrappers, an explicitly configured
`NODE27_<UNIT_STEM>_ENV_FILE` is also a primary environment dependency.
Capture its private bytes through the same no-follow reader as `EnvironmentFile`
and literal shell-source paths; observe rather than source or inject it.
Freeze the effective unit `Environment` assignments and compare their values
independently of display ordering. The optional secondary cold-lane env reference
is not a substitute for the wrapper's primary file. Governance's primary file
must carry the explicit original PGDATA setting before preparation so the
existing narrow target-only update can be verified before writer restoration.
Do not retrofit missing observations into an active older journal: complete its
supported recovery first, then create a new workspace with the corrected observer.
Native C-escaped or duplicate assignments are unsupported and refuse rather
than being decoded ambiguously; ordinary quoted paths with spaces are supported.

```bash
"${MIGRATE[@]}" --workspace "$WORKSPACE" --action copy --enforce
"${MIGRATE[@]}" --workspace "$WORKSPACE" --action plan
```

Require `copy_verified` and unchanged source/target identities before:

```bash
"${MIGRATE[@]}" --workspace "$WORKSPACE" --action activate --enforce
"${MIGRATE[@]}" --workspace "$WORKSPACE" --action plan
```

Post-prepare actions derive frozen configuration from private `state.json`;
conflicting overrides refuse. A partial copy stays preserved, never silently
retried or deleted. Activation changes only the permanent PGDATA host bind;
the two unrelated binds, effective configuration, ports, resources and resolved
image remain. The original container stays stopped and retained by recorded ID.
Temporary copied-HBA rules reject every business LOGIN except verified display
TCP reads, retain original authentication rules, and allow only trusted local
maintenance admin. Original HBA bytes and the owned replacement digest remain
private. The original cluster's HBA is never edited.

Require `activated_readonly`, actual display SELECT success and an actual
ingest-credential connection/write rejection, including `BEGIN READ WRITE`;
a `default_transaction_read_only` GUC or SELECT alone is not proof. No accepted
business write is allowed before release. Only the display fence may lift;
all business fences stay. Repeat the identical baseline SQL/API/browser/content
checks now. No image/app/schema upgrade to “fix” a failed SLO.

### D. Pre-release rollback, release, and current-data recovery

Before `writes_released`, any failed gate or incomplete prepare/copy/activation
uses the **same workspace**. If the governance PGDATA env value was already
changed to the target, restore its exact original value and original file bytes
before invoking rollback; rollback requires the original environment before
it can complete. Do not alter other configuration or the foreign hold:

```bash
"${MIGRATE[@]}" --workspace "$WORKSPACE" --action plan
"${MIGRATE[@]}" --workspace "$WORKSPACE" --action rollback --enforce
```

Rollback re-observes frozen Docker IDs/config/path identities and durable fence
ownership, restores the exact original container/restart policy and original
scheduling/daemon state, and retains both directories. On interruption during
the operation's own container rename or restart-policy transition, inspect
`plan` and continue `rollback` in the same workspace: the recorded original
ID and journaled transition, not a stale pre-transition name/config snapshot,
identify recoverable owned state. A name match, lost flock or reboot is not
ownership. Unknown candidates/config/fences report recovery required; never
`docker rm` by name or hand-edit the state to force success. Original database
readiness and display readiness must be established before writers resume;
an issued start command or running container alone is insufficient.
Confirm `rolled_back`, original bind/config, reads and original unit states.
Do not replay a formerly active completed oneshot. Foreign capacity hold and
pins remain.

The deployed governance env must name the exact verified current target in
`NODE27_GOVERNANCE_PGDATA_ROOT`; inspect that value without printing private env
contents. The template now names `/home/nwm/nhms-primary/pgdata` (2026-11-05
rebuild; the deployed env was changed to the same value by the operator, backup
`.bak-pre-2t-pgdata-20261105`), but changing source/template does not change the
deployed env or OLD pinned comparator.
Preserve private mode and runtime pins; do not install the new checkout's units.
Restore the original env value only as part of the corresponding pre-write
PGDATA rollback, never while the migrated target remains the live cluster.
Current PGDATA must be charged once to its observed filesystem; retained old
bytes are `/home` residual use, not live PGDATA. Unknown device attribution
must report unavailable, never zero. This does not activate the cold lane.

Release requires a separate explicit human write GO after all pre-write
checks; it is **irreversible with respect to the old snapshot**:

```bash
"${MIGRATE[@]}" --workspace "$WORKSPACE" --action release --enforce
"${MIGRATE[@]}" --workspace "$WORKSPACE" --action plan
```

The tool durably sets monotonic `state.json.writes_released=true` **before**
restoring exact original candidate HBA/reloading or lifting writer fences.
Do not manually remove HBA rules, run controlled ingest or start writers first.
If release crashes after that marker, stale rollback remains forbidden even
when no write completion can be confirmed. Re-run only `release` with the same
workspace after inspection; it revalidates candidate identity, owned name/
restart-policy transitions, HBA and remaining fences and continues forward,
not through an obsolete read-only proof. If reboot left the marked candidate
stopped with restart disabled, release may journal and start only that exact
owned candidate after proving the original remains stopped and restart-disabled.
Never manually start the retained original after the marker. Establish current
database and display readiness before restoring writers; readiness failure
leaves the remaining writer fences in place and requires forward recovery,
never stale rollback.

After release, perform controlled ingest through the **OLD runtime** only
after the foreign hold owner separately authorizes that workload, then repeat
business-content/SLO checks and observe one natural serialized tick. Do not
copy #1895's `cd /home/nwm/NWM` ingest command blindly; use the actual pinned
runtime and deployed private ingest env. The hold is not automatically lifted
by successful release. Until these gates are complete, label live acceptance
pending and retain the maintenance evidence, not a fabricated final GO.

On any post-release failure, preserve the target/current data, journal and
both containers/directories; fence new business work using a separately owned
incident hold and diagnose without allowing two primaries. Repair the current
database/storage or recover from a fresh consistent current backup/copy to
healthy capacity (including all required WAL and dependencies). A planned
switch to another device must copy the **current clean-stopped cluster** or
restore accepted current backup/WAL under a new reviewed recovery procedure.
Never point the bind back at the old pre-release directory, even if “no writes
were expected.” The relocation CLI is not a post-write data-loss waiver.

Retain the old directory and stopped original after acceptance. This CLI never
deletes either. Disposal is a later, separately authorized operation only after
an independent backup/restore proof outside the same failure domain and a fresh
reference/ownership check proving the directory is no longer any running or
stopped container's required data. PR completion cannot authorize disposal,
remove the foreign capacity hold, or claim production placement changed.

## Retained PGDATA and display workloads

This is the retained workload entrypoint for #2240, not a new #1895 acceptance
project. [Bringup C1–C4](node-27-bringup-checklist.md) owns general runtime,
readonly DB, cross-plane identity and browser evidence. Its independent
`scripts/validate_readonly_db_boundary.py`, `services/production_closure/readonly_db_validation`,
frontend `test:e2e:live-c4-display` and §4.9 river-click producer/binder remain.
Do not start/redeploy display merely to observe an existing pinned runtime.

For a separately authorized PGDATA window, bind before/after observations to the
same real endpoints, reviewed tooling SHA, source/cycle/run/model/basin/segment
identities and unchanged business content. Cover GFS and IFS latest-product,
forcing and river series/valid-times, `/` river click and `/ops` readonly behavior.
Use representative uncompressed and compressed windows already present; do not
manufacture a selective-cold sample. Preserve SQL/API/browser one-warm-up plus
20-sample requirements and thresholds in PGDATA §B. SQL uses the shipping M11
`forecast_series()` explicit-cycle path: no relevant fact Seq Scan or all-chunk
decompression; normal `DecompressChunk` of its own candidate is allowed. Buffer
accounting is root Plan Shared Hit+Read, not summed parent/child counters.
Missing DB/browser evidence remains pending, never mocked PASS.

SQL/API measurement is owned by the PGDATA workload CLI. It captures the
shipping explicit-cycle `forecast_series()` named query once, then discards
one warmup and accepts 20 serial SQL EXPLAIN and local forecast-series API
samples. Isolated receipts never imply live acceptance. Published
`query.parameters` is the existing typed representation
(`{mapping:...}`, datetime `{datetime:UTC ISO}`, sequence `{sequence:[...]}`).
To reproduce the recorded digest, normalize captured SQL with
`" ".join(sql.split())`, pair it with the published typed `query.parameters`
envelope, serialize compact key-sorted JSON `{sql,parameters}` with
`ensure_ascii=False` and `allow_nan=False`, encode UTF-8, then SHA-256.
General redaction still applies; only that validated parameter block is restored.
Every receipt (`schema_version` `1.1`, #2418) also carries a `server` block,
taken on the measuring session after the readonly proof and before any sample:
`database` (`current_database()`), `system_identifier` (`pg_control_system()`,
a decimal string), `server_version`, and `server_addr` / `server_port`
(`inet_server_addr()` / `inet_server_port()`: NULL over a unix socket, the
container-internal `127.0.0.1:5432` over TCP on node-27). It holds no DSN, user
or password. When the identifier cannot be read (`pg_control_system()` not
executable by the session role, failing, or NULL) a `live` run refuses
`SERVER_IDENTITY_MISSING` and writes no file; an `isolated` run records `null`
and keeps sampling under the same `SET LOCAL` timeouts. **A live receipt's
`server.system_identifier` must equal node-27's** (`SELECT system_identifier
FROM pg_control_system()` as `nhms_display_ro` on the primary). Limitation:
`initdb` sets the identifier and every physical clone copies it (pg_basebackup,
a PGDATA copy or snapshot, a streaming standby), so it tells independently
initialised clusters apart (a disposable test database shows a different value)
but not a physical copy from its origin; the :55433 cluster of the retired node-22 host (archived,
stopped rollback archive, not current topology, do not connect) may share
node-27's lineage. Read the block as cluster lineage, not as host
identity. It names the SQL-sample cluster only: API samples go through the
display API's own DSN. Archived `1.0` receipts have no `server` block and stay
as they are.
Receipts are written through a private staged sibling and exclusive publication
so the final path is mode-0600 from the first byte and a pre-publish
write/fsync failure leaves no partial final.
Reader credentials use a descriptor-bound mode-0600 nonsymlink private DSN
file for `nhms_display_ro` (not `display.env` or shell sourcing). Invalid UTF-8
DSN bytes refuse `DSN_FILE_INVALID`. Repeat the same frozen inputs for
representative uncompressed and compressed windows already present. Browser
click P95 remains independent C4/river-click (`<2s`). Readonly DB remains
`scripts/validate_readonly_db_boundary.py`. Controlled ingest remains PGDATA
§D under the hold owner's separate authorization. Do not point operators at
withdrawn `node27_issue1895_performance_oracle.py`.

The receipt's evidence grade is explicit. `--evidence-kind` defaults to
`isolated`, and an isolated receipt still never implies live acceptance. Ask
for `--evidence-kind live` only when every admission below holds in the same
run; the CLI otherwise refuses fail-closed and leaves no file at `--output`:

- the measured session proves `transaction_read_only` with `current_user =
  nhms_display_ro` (else `SQL_NOT_READONLY` / `DSN_ROLE_INVALID`);
- `--reviewed-sha` equals the HEAD of the checkout the CLI executes from, whose
  tracked files are unmodified (else `INPUT_SHA_UNBOUND`, or
  `INPUT_SHA_HEAD_UNAVAILABLE` when that HEAD cannot be determined at all —
  not a checkout, no usable `git`, timeout, unusable output). Untracked
  evidence directories do not refuse, so node-27's working checkout qualifies.
  That checkout must be its own repository root: a tree unpacked inside another
  checkout, or a redirecting `GIT_DIR`/`GIT_WORK_TREE`, refuses
  `INPUT_SHA_HEAD_UNAVAILABLE` rather than answering with the surrounding
  repository's HEAD (the CLI ignores those variables);
- the `packages.common.node27_pgdata_workload*` modules resolve under that same
  checkout (else `INPUT_RUNTIME_UNBOUND`). Run `live` from one checkout, not as
  published script bytes with `PYTHONPATH` pointed at a different tree
  (§4.10.6's `~/.local/state/issue1987-tools/<commit>/` layout): the HEAD would
  then describe a tree that did not supply the measuring code.

Pass the already reviewed SHA the run is accepted under and let the CLI refuse
if the checkout is not on it. Do not derive that value from the checkout
itself (`REVIEWED_SHA=$(git rev-parse HEAD)`): that restamps whatever happens
to be checked out instead of binding the receipt to reviewed code. Use
`git -C <checkout> status --porcelain` beforehand if you need to see which
tracked file is dirty. The `live` grade therefore needs a working `git` at
runtime; the `isolated` grade resolves no HEAD and gains no such dependency.
The invocation below is the isolated one — no flag, unchanged. For a live
receipt append `--evidence-kind live` to the same invocation; any other value
is an argparse usage error (`QUERY_USAGE`).

```bash
uv run --no-sync python scripts/node27_pgdata_workload.py measure \
  --reader-dsn-file "$READER_DSN_FILE" \
  --api-origin "$API_ORIGIN" \
  --basin-version-id "$BASIN_VERSION_ID" \
  --river-network-version-id "$RIVER_NETWORK_VERSION_ID" \
  --segment-id "$SEGMENT_ID" \
  --issue-time "$ISSUE_TIME" \
  --run-id "$RUN_ID" \
  --model-id "$MODEL_ID" \
  --source "$SOURCE" \
  --reviewed-sha "$REVIEWED_SHA" \
  --output "$WORKLOAD_RECEIPT"
```

Independent C4's local producer/binder remains. The
outer reviewed-SHA/exact-byte digest and file-identity guarantee is owned by
Bringup-C4 production acceptance:

- Code owner: `services/production_closure/c4_production_acceptance.py`
  (IO: `services/production_closure/c4_production_acceptance_io.py`).
- Public CLI: `scripts/node27_c4_production_acceptance.py` freeze / bind /
  verify. Default bind/verify invoke the unchanged
  `apps/frontend/scripts/c4-receipt-binder.mjs` through
  `packages/common/node27_pgdata_command.run_bounded_command`; there is no
  fake PASS path and no user-supplied binder executable.
- Provenance: operator-supplied already-approved delivery/C1 record
  (`status=PASS`, `head_sha`, `reviewed_sha`). Freeze binds those selected
  fields plus the five C4 inputs and a full-precision UTC timestamp. Do not
  floor the freeze instant. After freeze, wait across the next whole second
  (`sleep 1` is sufficient) before recording `C4_CMD_START`, then run the
  existing live-C4 lane with the current frontend/API origins and C4
  basin/segment pins, then record `C4_CMD_END` and pass that same named
  bracket to bind/verify:

```bash
uv run --no-sync python scripts/node27_c4_production_acceptance.py freeze \
  --approved-record "$APPROVED_RECORD" \
  --reviewed-sha "$REVIEWED_SHA" \
  --receipt "$C4_RECEIPT" \
  --frontend-origin "$FRONTEND_ORIGIN" \
  --api-origin "$API_ORIGIN" \
  --basin-id "$PLAYWRIGHT_LIVE_C4_BASIN_ID" \
  --segment-id "$PLAYWRIGHT_LIVE_C4_SEGMENT_ID" \
  --output "$C4_FREEZE"
sleep 1
C4_CMD_START=$(/usr/bin/date -u +%s)
test ! -e "$C4_RECEIPT"
cd "$REPO_ROOT" || { echo "BLOCKED: REPO_ROOT unreachable"; exit 1; }
set +e
PLAYWRIGHT_LIVE_BASE_URL="$FRONTEND_ORIGIN" \
PLAYWRIGHT_LIVE_API_BASE_URL="$API_ORIGIN" \
PLAYWRIGHT_LIVE_C4_BASIN_ID="${PLAYWRIGHT_LIVE_C4_BASIN_ID:?current C4 basin pin is required}" \
PLAYWRIGHT_LIVE_C4_SEGMENT_ID="${PLAYWRIGHT_LIVE_C4_SEGMENT_ID:?current C4 segment pin is required}" \
PLAYWRIGHT_LIVE_C4_RECEIPT_PATH="$C4_RECEIPT" \
corepack pnpm@10.11.0 --dir "$REPO_ROOT/apps/frontend" run test:e2e:live-c4-display
C4_CMD_EXIT=$?; set -e
C4_CMD_END=$(/usr/bin/date -u +%s)
test "$C4_CMD_EXIT" = "0"
uv run --no-sync python scripts/node27_c4_production_acceptance.py bind \
  --freeze "$C4_FREEZE" \
  --reviewed-sha "$REVIEWED_SHA" \
  --cmd-start "$C4_CMD_START" \
  --cmd-end "$C4_CMD_END" \
  --output "$C4_BINDING"
uv run --no-sync python scripts/node27_c4_production_acceptance.py verify \
  --freeze "$C4_FREEZE" \
  --binding "$C4_BINDING" \
  --reviewed-sha "$REVIEWED_SHA" \
  --output "$C4_ACCEPTANCE"
```

- Missing/mismatched SHA, source swap, or changed C4 bytes/file identity
  refuse. Local C4 CLI PASS cannot replace outer acceptance or independent
  C1-C3 evidence. The C4 closed schema/CLI remains unchanged.
- This registers the R1.6 C4 owner and the R1.4 SQL/API measure command. It
  does not claim C1-C3, remaining R1.5, or the epic is done.
Existing controlled-ingest/natural-tick and pre/post-write rollback obligations
stay in PGDATA §D, subject to the actual hold owner's separate authorization.

## #1895 controlled live rollout (node-27 cold residency)

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-16
- archive_scope: section, through G8 and its stop/rollback tables
- retained_for: historical cold rollout and failed-window evidence; commands and retry/closure demands withdrawn, source retirement complete, R5.2 handoff committed 2026-09-16

The following is the **withdrawn historical procedure**, not authorization to create
`nhms_cold`, move chunks, retry G1 or run a fresh G0–G8 window. Its former gate
order and safety evidence are preserved for audit. Source retirement is
complete; R5.2 effective-deployment handoff committed 2026-09-16. Use the
current retirement authority and retained workload entrypoint above, not these
commands, for current work.

> **STOP — the gate order is load-bearing.** G0…G8 run inside one maintenance
> window and each gate's artifact is consumed by the next. No node-27 command
> from G1 onward runs before G0 is proven, and G6 cannot issue movement SQL
> unless G3 and G5 both produced current-run artifacts bound to the same SHA. A
> failed gate ends the window: fix in a PR and restart at G0 on a new reviewed
> SHA. The general/manual container-recreation procedure in **§4.3.3** and the
> generic `node-27-database-container-operations` recreate recipe are
> **forbidden** entrypoints for this cold bind — they appear *elsewhere* in
> this file, and "elsewhere" does not mean "less binding". Only
> `scripts/node27_cold_tablespace_install.py` (G5) may create, mutate, or roll
> back the cold bind, the `nhms-db` container, or the tablespace catalog.
>
> **STOP — rollback is fixed by the shipping installer state machine, and only
> three states exist.** (1) An install that failed or was interrupted while the
> private recovery authority is still live: the *next invocation of the exact
> same installer command* starts with `reconcile()`, which owns the rollback —
> never any operator SQL, `docker`, path, or catalog action, and never a
> rollback CLI (there is none). (2) A terminal `installed` receipt: the
> installer already closed and durably removed that authority, so nothing is
> left to roll back — a later invocation is observation-only
> (`already_ready`). (3) **Every** trigger after a terminal install, including
> a post-install pre-movement failure with **zero groups moved**, stops later
> work and **preserves** the installed topology; there is no `groups_moved`
> field in the installer receipt, no rolled-back-at-zero operation, and no
> live move-back entrypoint.
>
> **STOP — #2224 origin-chunk parity must merge before a G1 retry.** The failed
> `a8db554d6402bec642e9a05627eae64b2b79aec3` G1 census/bracket reached its
> finite parity timeout and produced no census, capacity policy, or valid-times
> baseline. None of those absent artifacts, and none of that failed window, is
> reusable evidence. Start a fresh maintenance window from G0 at a new exact
> merged SHA. Production parity reads the mandatory current durable origin
> relation; it never reads the parent hypertable or current compressed sibling,
> and its finite timeout remains unchanged.
>
> **STOP — #2290 and #2291 must both be merged before a fresh G0.** Cold
> admission requires the canonical post-expand narrow river parent; wide river,
> including wide tables carrying surrogate keys, and every legacy parent are
> excluded. Canonical forcing retains its current shape. A narrow river remains
> valid when legacy is absent. Capture fresh census, parity, intent and readiness
> artifacts at the same reviewed revision and physical parent identity; never
> reuse pre-expand or cross-revision artifacts. With #2291 pending, the existing
> count contract below is unchanged and production rollout remains HOLD.

| Gate | Name | Blocks the next gate until proven |
|------|------|-----------------------------------|
| G0 | reviewed-SHA readiness | Local gates pass and this runbook is merged; no node-27 access before that |
| G1 | pre-target read-only census | Exactly the required complete all-source groups plus a canonical-decimal capacity policy |
| G2 | production root evidence | Root-owned schema-`1.0` mdadm/SMART/backup envelopes pass the unchanged production parsers |
| G3 | exact-SHA isolated oracle | Current-run `--mode isolated-cluster` PASS with complete cold move, inverse move-back, parity, cleanup |
| G4 | writer drain and env | Every writer/timer quiesced, locks free, mode-0600 env, budget preflight |
| G5 | #1894 installer | Dry-run then one `--enforce` install; identity, catalog, bind and readback proven |
| G6 | one group at a time | Per-group current-run receipt passes every readback before the next group |
| G7 | quiesced verification | Hot placement, ingest smoke, real-DB pytest, C1-C4, plans, #1342, valid-times, GFS/IFS |
| G8 | preliminary GO, natural tick, closure | Written GO, one natural serialized tick, evidence merge, close, archive |

### Rollout conventions

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: withdrawn rollout conventions; commands are historical, not authorized

- `$CHECKOUT` is `/home/nwm/NWM` on node-27 and every command runs from it.
- Every repository Python entrypoint runs through
  `uv run --no-sync python scripts/<entry>.py`; every inline observation helper
  runs through the pinned absolute interpreter
  `/home/nwm/NWM/.venv/bin/python`. There is no bare `python`/`python3`, no
  `sudo`-invoked repo Python, and no `uv run` without `--no-sync` anywhere in
  this section — `--no-sync` is what keeps an operator shell from rebuilding the
  shared environment mid-window (the interpreter rule for the compute hosts in `CLAUDE.md` is
  the same hazard). The `.venv` path is also the exact interpreter a systemd
  `ExecStart` uses, so observation and execution bind the same code.
- **A historical receipt is never evidence for a 4.x observation, and file
  existence alone never satisfies one.** Every accepted artifact must come from
  *this* invocation and match the six checks below. `$BRACKET_FILE` is written by
  the fence that produces the artifact: line 1 is its UTC start, line 2 its UTC
  end, line 3 its exit code. The current-run binder is one inline Python that
  asserts, for the exact invocation's artifact: mode `0600`; `generated_at`
  inside `[start, end]`; freshness `<= 900` seconds; `head_sha` equals the
  reviewed SHA; real `mode`/`outcome` values (per schema); and every value is a
  short canonical decimal. A missing, stale, wrong-SHA, out-of-bracket,
  wrong-mode, wrong-outcome, or non-zero-exit artifact is a NO-GO row of the
  trigger table. This is also why #1938 is a non-blocking parser follow-up for
  this rollout: every operator-supplied value here is a short canonical decimal,
  and every GO binds the current run's receipt, head, bracket, mode, outcome and
  exit status instead of relying on a pre-existing clean file or a dirty
  worktree.
- **One maintenance shell owns G0…G8.** Execute the fenced blocks in their
  printed order in that same shell; `$RUN_ROOT`, `$RUN_STAMP`, `$REVIEWED_SHA`,
  `$UNITS_ENABLE_STATE`, `TIMER_BEFORE`, `SERVICE_BEFORE`, and the G8 `W8_PATH`
  are deliberately carried across fences. Never paste an individual downstream
  fence into a fresh shell.
- **Never print a DSN**, never `set -x` in a fence that carries one, never
  commit or paste an artifact containing credentials, and never `git stash pop`
  on node-27. Generated evidence lives under
  `/home/nwm/NWM/.nhms-issue1895-live/<run>`: the tree is mode `0700` and every
  artifact `0600`. Root-owned storage evidence lives in a private **root-owned**
  directory and is handed to the installer by pathname, read by descriptor.
  Evidence is never `source`d by a shell and never embedded in a shell variable.
- **The historical six is not authority.** Six compressed groups were observed
  on 2026-08-29; this and historical byte figures are not current acceptance.
  Supply an externally reviewed canonical `REQUIRE_COUNT` in 1..63. G1 must
  resolve exactly N complete eligible all-source groups from the live catalog.
  Never take an oldest-N subset, drop drifted groups, substitute legacy chunks,
  reuse historical keys, or retry with the observed count. G1 freezes N and
  `ORIGINAL_CENSUS_SHA256` once; every later gate consumes that same authority.

### G0 — Readiness at the reviewed SHA (no remote access)

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: withdrawn G0 readiness; no new cold-window gate

The reviewed SHA must already contain, as merged content and not a local
overlay: issue #1892 (`scripts/probe_compressed_chunk_cold_tablespace.py`),
issue #1893 (`scripts/node27_cold_residency.py`,
`packages/common/compressed_chunk_cold_*`), issue #1929 (numeric runtime
identity in `packages/common/compressed_chunk_cold_target.py`), issue #1894
(`scripts/node27_cold_tablespace_install.py`,
`packages/common/node27_cold_tablespace_*`), issue #1970 (river-click oracle),
issue #2123 (the promoted C4 producer/validator/private publisher/binder),
issue #2130 (C4 input-classification precedence), issue #2137 (this executable G0
runbook plus census/C1-C3/G8 owners, schemas, binders and acceptance routing),
and issue #2224 (mandatory durable-origin production parity). Issue #2137
merges this content without remote access; it consumes rather than reimplements
C4. #2224 must also be merged before any retry of G1.
Both #2290 (physical-parent admission) and #2291 (reviewed-count preparation)
must also be merged before starting a fresh G0; neither authorizes a live window.

**Step 1 — local readiness only (nothing on node-27 runs yet).** This runs on
the machine that owns the PR; it must not be confused with the node-27 session
in Step 2. Every command here is local, and none of them opens an SSH session:

```bash
set -euo pipefail
cd "$CHECKOUT"
test -z "$(git status --porcelain)"                            # tracked + untracked
openspec validate compressed-chunk-cold-tablespace-tiering --strict --no-interactive
uv run --no-sync ruff check .
REVIEWED_SHA="$(git rev-parse HEAD)"
printf 'REVIEWED_SHA=%s\n' "$REVIEWED_SHA"
```

The local readiness gate is the merge of this runbook's PR: it must pass the
issue-specific read-only fixture review, strict OpenSpec validation, this
section's contract tests, and normal CI. **No node-27 SSH, census, probe, or
install runs before that PR is merged** and before `REVIEWED_SHA` names its
merge commit. Re-run Step 1 inside the window with the same commands before
Step 2: the SHA node-27 lands on must equal the reviewed SHA exactly.

**Step 2 — one node-27 session, task 4.1+ only after #2137 merges and Step 1
proves green.** This step is forbidden while #2137 is under review; the child
must not execute this SSH fence. The `ssh` command is **not** a place to paste
the rest of the gate; the fence below is the whole
session entry, and the remote script is fed through a **quoted heredoc** so the
local shell cannot expand or execute any part of it. The reviewed SHA crosses
the boundary as an environment assignment in ssh's first remote argument — the
remote shell applies it before `bash -s`, and the heredoc body itself stays
literal. Nothing in the heredoc body runs locally:

```bash
set -euo pipefail
export REVIEWED_SHA
ssh -p 32099 nwm@210.77.77.27 "REVIEWED_SHA=$REVIEWED_SHA" bash -s <<'REMOTE'
set -euo pipefail
cd /home/nwm/NWM
test -z "$(git status --porcelain)"
git fetch origin
git merge-base --is-ancestor HEAD origin/master || {
  echo "NO-GO: HEAD is not an ancestor of origin/master" >&2; exit 1; }
git pull --ff-only origin master
test "$(git rev-parse HEAD)" = "$REVIEWED_SHA"
test -z "$(git status --porcelain)"
uv run --no-sync python -c 'import psycopg2'
REMOTE
```

The heredoc body is executed by `bash -s` **on node-27**, so a missing local
`REVIEWED_SHA` fails the empty-string comparison instead of letting the fence
pass locally. `git pull --ff-only` is the only permitted sync form; if it aborts
on an untracked collision, apply the repository's ff-only sync discipline (diff
against `origin/master`, back up outside the tree, then clear the collision) and
re-run Step 2. Never auto-`git stash pop`, never delete a gitignored evidence
directory, and never `checkout`/`reset` to force a SHA. **Any G0 failure stops
the window before it opens**: no census, probe, or install until the reviewed SHA
is reachable, clean, and running the merged runbook.

### G1 — Pre-target read-only census (no `nhms_cold` preflight)

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: withdrawn G1 census; no retry or cold-sample demand

The #1893 runner cannot serve as the census: its tick binds every observation to
the production target preflight (#1929), which refuses while `nhms_cold` is
absent. `scripts/node27_cold_residency_census.py` is the pre-target branch of the
same contract: it calls the shipped production owners
`ranked_candidates_from_execute`, `derive_bound_inventories`,
`collect_residency_group`, `compute_window_parity`,
`compression_before_bytes`, `retained_source_bytes` directly. `compute_window_parity`
receives the currently resolved `CatalogChunk` durable origin as mandatory input:
its one aggregate reads the exact quoted origin relation, never the parent
hypertable or current compressed sibling, while retaining the origin's half-open
window as a second identity fence. It uses the real
display watermark (`packages/common/display_watermark.py`) and the configured
compression lag, and is read-only by construction — one connection goes through
the driver's native `set_session(readonly=True, autocommit=False)` **before any
cursor SQL** (psycopg2 freezes the transaction read-write/read-only character at
`BEGIN` time, so a later `SET SESSION CHARACTERISTICS AS TRANSACTION READ ONLY`
would only change the *next* transaction and leave the observation transaction
read-write), with a verified `transaction_read_only` flag, the shipped bounded
per-hypertable catalog scan plus the shared catalog byte ceiling, a bounded
window scan, and single aggregate parity rows. It never calls target preflight,
never reads `Config.User`, and never issues movement SQL. This is why the census
may run **before** the target exists.

```bash
set -euo pipefail
cd /home/nwm/NWM
REPO_ROOT="/home/nwm/NWM"
umask 077
RUN_STAMP="$(/usr/bin/date -u +%Y%m%dT%H%M%SZ)"
RUN_ROOT="/home/nwm/NWM/.nhms-issue1895-live/$RUN_STAMP"
mkdir -p "$RUN_ROOT/census" "$RUN_ROOT/evidence" "$RUN_ROOT/receipts" "$RUN_ROOT/env"
chmod 700 "$RUN_ROOT" "$RUN_ROOT/census" "$RUN_ROOT/evidence" "$RUN_ROOT/receipts" "$RUN_ROOT/env"
test "$(git rev-parse HEAD)" = "$REVIEWED_SHA"
CENSUS_ARTIFACT="$RUN_ROOT/census/pre-target-$RUN_STAMP.json"
CENSUS_BRACKET="$RUN_ROOT/census/pre-target-$RUN_STAMP.bracket"
: "${REQUIRE_COUNT:?externally reviewed canonical count 1..63 is required}"
export CENSUS_ARTIFACT REQUIRE_COUNT REVIEWED_SHA
set -a
. /home/nwm/NWM/infra/env/node27-timeseries-compression.env   # DATABASE_URL + configured lag
set +a
_start="$(/usr/bin/date -u +%FT%T.%N%:z)"
rc=0
uv run --no-sync python scripts/node27_cold_residency_census.py \
  --require-count "$REQUIRE_COUNT" \
  --output "$CENSUS_ARTIFACT" || rc=$?
_end="$(/usr/bin/date -u +%FT%T.%N%:z)"
printf '%s\n%s\n%s\n' "$_start" "$_end" "$rc" > "$CENSUS_BRACKET"
test "$rc" -eq 0
export CENSUS_BRACKET
```

Exit `0` means `verdict=GO`; `1` means the census published a truthful `NO-GO`
artifact and the window is over; `2` is a config/HEAD/connection refusal with no
artifact. The census masks the DSN into `database_url_masked`, sets
`application_name=nhms-ts-cold-census` (inside `config`), and refuses a dirty or
unobservable worktree, so no artifact can claim a SHA that was never reviewed.

Prove the frozen preimage before anything else consumes it. The binder reads the
real artifact fields: `application_name`/`session_read_only` are **inside**
`config`, the verdict is `artifact["verdict"]` (never a `mode`/`outcome` on the
census), and every capacity value is a checked canonical decimal:

```bash
set -euo pipefail
test "$(stat -c '%a' "$CENSUS_ARTIFACT")" = "600"
/home/nwm/NWM/.venv/bin/python - "$CENSUS_ARTIFACT" "$REVIEWED_SHA" "$REQUIRE_COUNT" "$CENSUS_BRACKET" <<'PY'
import re, sys
from datetime import UTC, datetime
from pathlib import Path
from packages.common.node27_issue1895_private_receipt import read_held_private_json, read_held_private_text
from packages.common.node27_cold_residency_census_policy import parse_reviewed_count
from packages.common.node27_issue1895_census_bind import validate_original_census
path, head, required, bracket = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
required = parse_reviewed_count(sys.argv[3])
_raw, artifact, _facts = read_held_private_json(Path(path), label="G1 census", stage="census")
validate_original_census(artifact, expected_count=required, reviewed_sha=head)
bracket_text = read_held_private_text(Path(bracket), label="G1 census bracket", stage="census")
start, end, _rc = [line.strip() for line in bracket_text.splitlines() if line.strip()]
def _utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
decimal = re.compile(r"^(?:0|[1-9][0-9]*)$")
generated = _utc(artifact["generated_at"])
assert artifact["artifact"] == "nhms-node27-cold-residency-census"
assert artifact["artifact_version"] == "1.0"
assert artifact["verdict"] == "GO", artifact["blockers"]
assert artifact["head_sha"] == head
assert artifact["config"]["application_name"] == "nhms-ts-cold-census"
assert artifact["config"]["session_read_only"] is True
assert _utc(start) <= generated <= _utc(end)
assert artifact["cluster"]["server_version"].startswith("15.2")
assert artifact["cluster"]["timescaledb_version"] == "2.10.2"
assert len(artifact["group_keys"]) == required == artifact["resolved_group_count"]
assert len(set(artifact["group_keys"])) == required, "duplicate census key"
assert artifact["residency_counts"] == {"all_source": required}, artifact["residency_counts"]
for group in artifact["groups"]:
    assert group["residency"] == "all_source" and group["is_compressed"] is True
    assert group["compressed"] is not None, "no current compressed sibling"
    assert group["member_count"] == len(group["members"]) > 0 and group["parity"] is not None
    assert group["member_digest"] and group["group_digest"] and group["inventory_digest"]
    assert group["before_compression_total_bytes"] > 0 and group["retained_source_bytes"] > 0
    assert {member["tablespace"] for member in group["members"]} == {"pg_default"}
policy = artifact["capacity_policy"]
assert policy["status"] == "resolved"
for key in ("E", "S", "cold_reserve_bytes", "wal_reserve_bytes", "install_required_bytes",
            "rollback_headroom_bytes", "installer_required_cold_free_bytes"):
    assert decimal.match(policy[key]) and policy[key] == str(int(policy[key])), key
assert policy["E"] == str(max(int(value) for value in policy["expansion_values"]))
assert policy["S"] == str(sum(int(value) for value in policy["retained_values"]))
assert policy["rollback_headroom_bytes"] == str(2 * int(policy["E"]))
assert policy["installer_required_cold_free_bytes"] == str(int(policy["S"]) + 2 * int(policy["E"]))
assert int(policy["wal_reserve_bytes"]) == int(policy["cold_reserve_bytes"]) == int(policy["E"])
for hot in artifact["hot_active_groups"]:
    assert hot["origin_tablespace"] == "pg_default", hot
print("census OK:", artifact["census_digest"])
PY
```

Freeze the reviewed count, whole held-file SHA256, capacity policy and semantic
digest into the mode-0600 file that G3/G4/G5 and later gates read. The write is an
**exclusive no-clobber private write**: `O_CREAT|O_EXCL` with mode `0600` from
the first byte, so a stale or racing file can never be replaced but only
refused, and the file never exists in a wider mode at any instant:

```bash
set -euo pipefail
POLICY_FILE="$RUN_ROOT/env/capacity-policy-$RUN_STAMP.env"
export CENSUS_ARTIFACT POLICY_FILE
/home/nwm/NWM/.venv/bin/python <<'PY'
import os, re
from pathlib import Path
from packages.common.node27_issue1895_private_receipt import read_held_private_json
from packages.common.node27_cold_residency_census_policy import parse_reviewed_count
from packages.common.node27_issue1895_census_bind import validate_original_census
from packages.common.node27_issue1895_private_receipt import read_held_private_text
from packages.common.node27_issue1895_probe import assert_report_within_command_bracket, parse_bracket_instant
from datetime import datetime
census_path = Path(os.environ["CENSUS_ARTIFACT"])
_raw, artifact, _facts = read_held_private_json(census_path, label="G1 census", stage="census")
count = parse_reviewed_count(os.environ["REQUIRE_COUNT"])
validate_original_census(artifact, expected_count=count, reviewed_sha=os.environ["REVIEWED_SHA"])
bracket = read_held_private_text(Path(os.environ["CENSUS_BRACKET"]), label="G1 bracket", stage="census")
lines = bracket.splitlines()
assert len(lines) == 3 and lines[2] == "0"
assert_report_within_command_bracket(
    report_mtime=datetime.fromisoformat(artifact["generated_at"].replace("Z", "+00:00")).timestamp(),
    start=parse_bracket_instant(lines[0]), end=parse_bracket_instant(lines[1]))
policy = artifact["capacity_policy"]
assert artifact["verdict"] == "GO"
decimal = re.compile(r"^(?:0|[1-9][0-9]*)$")
digest_re = re.compile(r"^[0-9a-f]{64}$")
values = {
    "E": policy["E"],
    "S": policy["S"],
    "COLD_RESERVE": policy["cold_reserve_bytes"],
    "WAL_RESERVE": policy["wal_reserve_bytes"],
    "INSTALL_REQUIRED": policy["install_required_bytes"],
    "ROLLBACK_HEADROOM": policy["rollback_headroom_bytes"],
}
for name, value in values.items():
    assert decimal.match(value), name
digest = artifact["census_digest"]
assert digest_re.fullmatch(digest), "CENSUS_DIGEST"
payload = "".join(f"{name}={value}\n" for name, value in values.items()) + f"CENSUS_DIGEST={digest}\n"
payload += f"REQUIRE_COUNT={count}\nORIGINAL_CENSUS_SHA256={_facts['sha256']}\n"
target = os.environ["POLICY_FILE"]
flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
fd = os.open(target, flags, 0o600)
try:
    os.fchmod(fd, 0o600)
    view = memoryview(payload.encode("utf-8"))
    while view:
        written = os.write(fd, view)
        view = view[written:]
    os.fsync(fd)
finally:
    os.close(fd)
PY
test "$(stat -c '%a' "$POLICY_FILE")" = "600"
set -a
. "$POLICY_FILE"
set +a
export ORIGINAL_CENSUS="$CENSUS_ARTIFACT"
test "$COLD_RESERVE" = "$E" && test "$WAL_RESERVE" = "$E"
test "$INSTALL_REQUIRED" = "$S"
test "${#E}" -le 20 && test "${#S}" -le 20
```

Immediately capture the **pre-mutation** public valid-times baseline, because a
baseline taken after migration cannot prove non-regression. This is the *only*
place the baseline may be captured: if the public API is not reachable here,
the window is NO-GO — never defer it to G7:

```bash
set -euo pipefail
VALID_TIMES_URL="http://127.0.0.1:8080/api/v1/layers/discharge/valid-times"
BASELINE_FILE="$RUN_ROOT/census/valid-times-baseline.json"
BASELINE_BRACKET="$RUN_ROOT/census/valid-times-baseline.bracket"
_start="$(/usr/bin/date -u +%FT%T.%N%:z)"
rc=0
/usr/bin/curl -fsS --max-time 30 "$VALID_TIMES_URL" > "$BASELINE_FILE" || rc=$?
_end="$(/usr/bin/date -u +%FT%T.%N%:z)"
printf '%s\n%s\n%s\n' "$_start" "$_end" "$rc" > "$BASELINE_BRACKET"
test "$rc" -eq 0
chmod 600 "$BASELINE_FILE" "$BASELINE_BRACKET"
/home/nwm/NWM/.venv/bin/python - "$BASELINE_FILE" "$BASELINE_BRACKET" <<'PY'
import sys
from pathlib import Path
from packages.common.node27_issue1895_private_receipt import read_held_private_json, read_held_private_text
path, bracket = sys.argv[1], sys.argv[2]
_raw, document, _facts = read_held_private_json(Path(path), label="G1 valid-times baseline", stage="census")
bracket_text = read_held_private_text(Path(bracket), label="G1 valid-times baseline bracket", stage="census")
lines = [line.strip() for line in bracket_text.splitlines() if line.strip()]
assert len(lines) == 3 and lines[2] == "0", lines
assert document["request_id"] and document["status"] == "ok", document
data = document["data"]
assert data["valid_times"] and data["observed_count"] > 0, data
assert len(data["valid_times"]) == len(data["items"]) == data["observed_count"], data
assert all(isinstance(item, str) and item for item in data["valid_times"]), data
print("valid-times baseline count:", data["observed_count"])
PY
```

The baseline capture window is bracketed and mode `0600`; G7 compares the
post-migration response against this file only (the `valid_times` are business
forecast times and are never compared to capture wall time), and a capture
failure here is a trigger row, not a G7 problem to paper over.

#### Capacity policy — what each number is, and what it is not

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: historical cold capacity policy, not PGDATA/governance admission

| Symbol | Value | Consumed by |
|--------|-------|-------------|
| `E` | checked positive `max(before_compression_total_bytes)` over the census groups | cold reserve, WAL reserve, rollback headroom |
| `S` | checked positive `sum(retained_source_bytes)` over the census groups | installer install requirement |
| `COLD_RESERVE` | `E` | `NODE27_COLD_RESIDENCY_COLD_RESERVE_BYTES` |
| `WAL_RESERVE` | `E` | `NODE27_COLD_RESIDENCY_WAL_RESERVE_BYTES` |
| `INSTALL_REQUIRED` | `S` | installer `--install-required-bytes` |
| `ROLLBACK_HEADROOM` | `2*E` | installer `--rollback-headroom-bytes` |

> **Retired env names (#3146).** No code, wrapper or template reads the
> `NODE27_COLD_RESIDENCY_*` keys named here any more; the cold-residency lane they configured is
> retired. They are kept only as the record of this superseded procedure; do not set them.

All four are short canonical decimal byte strings produced by checked
arithmetic: the census refuses on a negative, zero, out-of-range, or
overflowing value rather than rounding, truncating, or defaulting, and each is
recomputed from **fresh live expansion in this window** — never a probe,
historical, or disposable observation. Runtime decision per group, from free
bytes sampled immediately before that group: cold free is at least that group's
expansion plus `E`, and hot free is at least `E`. Installer decision: cold free
is at least `S + 2E`.

`WAL_RESERVE=E` is an **intentionally conservative same-order proxy derived from
fresh live expansion**. It is not a measured WAL figure, not a per-group WAL
attribution, not an LSN calculation, and never the disposable `165736`-byte
observation recorded by the #1892 probe. Quoting it as a WAL measurement is a
documentation defect; shrinking it because "the WAL was smaller" is a trigger row.

### G2 — Production root evidence (never the synthetic helper)

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: withdrawn G2 cold evidence setup; no root or deployment authorization

The installer consumes descriptor-bound, root-owned JSON envelopes. **This is the
production contract, not the #1894 disposable oracle:
`scripts/node27_cold_tablespace_root_evidence_setup.py` is disposable-only and
MUST NOT be invoked for a live install** — it refuses production path prefixes
and synthesizes mdadm/SMART/backup payloads. A missing
`/usr/local/sbin/nhms-backup-inventory` producer is NO-GO; there is no
hand-written substitute and no operator-authored coverage claim.

The cold lane remains inactive. The frozen G2 example below still uses its
pre-relocation `/home/nwm/nhms-pgdata` input; it is not current PGDATA evidence
and must not be run as a migrated-production recipe. Any later cold-install
window must separately reconcile its target/backup contract with live host
`/data/GHDC/nhms-primary/pgdata`; #2273 changes neither that installer nor its
activation authority.

| Envelope field | Required value |
|----------------|----------------|
| `schema_version` | `1.0` |
| `hostname` | exactly the `/bin/hostname` output also passed as `--evidence-hostname` |
| `captured_at` | UTC RFC3339, age <= `900` seconds at installer validation |
| owner / mode | `root:root` (uid `0`) / `0600`, regular, no-follow, descriptor-pinned |
| mdadm argv / subject | `/usr/sbin/mdadm --detail /dev/md0` / `array_device=/dev/md0` |
| SMART argv / subject | `/usr/sbin/smartctl -H <DEVICE>` for **each of exactly the two** parsed active-sync members / `device=<DEVICE>` |
| backup argv | `/usr/local/sbin/nhms-backup-inventory --json` |
| backup subject | `pgdata=/home/nwm/nhms-pgdata`, `external_pg_tblspc_targets` = sorted catalog-derived targets plus the cold container path |
| `covered_paths` | producer's own verbatim list, proven by the shipping parser to include PGDATA, every sorted external `pg_tblspc` target, and `/home/postgres/pgdata/tablespaces/nhms_cold` |
| `output` | nonempty verbatim producer output for every envelope |

```bash
set -euo pipefail
cd /home/nwm/NWM
EVID_ROOT=/home/nwm/.nhms-issue1895-evidence
/bin/sudo -n /usr/bin/install -d -m 700 -o root -g root "$EVID_ROOT"
STAGE="$RUN_ROOT/evidence/stage"
mkdir -p "$STAGE"; chmod 700 "$STAGE"
for PRODUCER in /usr/sbin/mdadm /usr/sbin/smartctl /usr/local/sbin/nhms-backup-inventory; do
  test -x "$PRODUCER" || { echo "NO-GO: production evidence producer $PRODUCER is absent" >&2; exit 1; }
done
CAPTURED_AT="$(/usr/bin/date -u +%FT%TZ)"
HOST_NAME="$(/bin/hostname)"
test -n "$HOST_NAME"
ARRAY_DEVICE=/dev/md0
PGDATA_HOST=/home/nwm/nhms-pgdata
COLD_HOST_PATH=/data/GHDC/nhms-cold-tablespace
COLD_CONTAINER_PATH=/home/postgres/pgdata/tablespaces/nhms_cold

/bin/sudo -n /usr/sbin/mdadm --detail "$ARRAY_DEVICE" > "$STAGE/mdadm.raw"
test -s "$STAGE/mdadm.raw"
MD0_MEMBERS="$(/usr/bin/awk '/^[[:space:]]*[0-9]+[[:space:]]+[0-9]+[[:space:]]+[0-9]+[[:space:]]+[0-9]+[[:space:]]/ && $NF ~ "^/dev/" { print $NF }' "$STAGE/mdadm.raw" | /usr/bin/sort -u)"
test "$(printf '%s\n' "$MD0_MEMBERS" | /usr/bin/wc -l)" -eq 2
for DEVICE in $MD0_MEMBERS; do
  /bin/sudo -n /usr/sbin/smartctl -H "$DEVICE" > "$STAGE/smart.$(/usr/bin/basename "$DEVICE").raw"
  test -s "$STAGE/smart.$(/usr/bin/basename "$DEVICE").raw"
done
/bin/sudo -n /usr/local/sbin/nhms-backup-inventory --json > "$STAGE/backup.json"
test -s "$STAGE/backup.json"
```

Capture the **fresh live** external `pg_tblspc` targets now (never reuse the G1
artifact's list as the current catalog) and build the schema-`1.0` envelopes.
The `output` value is the producer file's **verbatim text** (mdadm/SMART raw
output and the backup producer's exact JSON text — never a json round-trip), and
`covered_paths` is the producer's **own verbatim list** checked for the required
members with no union:

```bash
set -euo pipefail
EXTERNAL_RC=0
/usr/bin/docker exec nhms-db psql -U nhms -d nhms -tA -F'|' -P pager=off -c \
  "SELECT spcname, pg_tablespace_location(oid) AS location FROM pg_tablespace WHERE pg_tablespace_location(oid) <> '' ORDER BY location, spcname" \
  > "$STAGE/external-targets.txt" || EXTERNAL_RC=$?
test "$EXTERNAL_RC" -eq 0 || { echo "NO-GO: external tablespace query failed" >&2; exit 1; }
export STAGE CAPTURED_AT HOST_NAME ARRAY_DEVICE PGDATA_HOST COLD_CONTAINER_PATH
/home/nwm/NWM/.venv/bin/python <<'PY'
import json, os
stage = os.environ["STAGE"]
mdadm_output = open(f"{stage}/mdadm.raw", encoding="utf-8").read()
members = []
for line in mdadm_output.splitlines():
    fields = line.split()
    if len(fields) >= 6 and all(item.isdigit() for item in fields[:4]) and fields[-1].startswith("/dev/"):
        assert "active sync" in " ".join(fields[4:-1]).lower(), f"member {fields[-1]} is not active sync"
        members.append(fields[-1])
assert sorted(members) == sorted(set(members)) and len(members) == 2, members
external_rows = []
for line in open(f"{stage}/external-targets.txt", encoding="utf-8"):
    line = line.rstrip("\n")
    if not line:
        continue
    name, separator, location = line.partition("|")
    assert separator and location.startswith("/"), line
    external_rows.append({"spcname": name, "location": location})
targets = sorted({row["location"] for row in external_rows} | {os.environ["COLD_CONTAINER_PATH"]})
backup_text = open(f"{stage}/backup.json", encoding="utf-8").read()
backup_document = json.loads(backup_text)
covered = list(backup_document["covered_paths"])
missing = [item for item in (os.environ["PGDATA_HOST"], *targets) if item not in covered]
assert not missing, f"producer did not cover: {missing}"
envelopes = {
    "mdadm": {
        "argv": ["/usr/sbin/mdadm", "--detail", os.environ["ARRAY_DEVICE"]],
        "subject": {"array_device": os.environ["ARRAY_DEVICE"], "members": sorted(members)},
        "output": mdadm_output,
    },
    "backup": {
        "argv": ["/usr/local/sbin/nhms-backup-inventory", "--json"],
        "subject": {"pgdata": os.environ["PGDATA_HOST"], "external_pg_tblspc_targets": targets},
        "output": backup_text,
        "covered_paths": covered,
    },
}
for device in members:
    token = device.rsplit("/", 1)[-1]
    envelopes[f"smart.{token}"] = {
        "argv": ["/usr/sbin/smartctl", "-H", device],
        "subject": {"device": device},
        "output": open(f"{stage}/smart.{token}.raw", encoding="utf-8").read(),
    }
for name, item in envelopes.items():
    assert item["output"].strip(), f"empty output for {name}"
    document = {
        "schema_version": "1.0",
        "captured_at": os.environ["CAPTURED_AT"],
        "hostname": os.environ["HOST_NAME"],
        "command": {"argv": item["argv"]},
        "subject": item["subject"],
        "output": item["output"],
    }
    if "covered_paths" in item:
        document["covered_paths"] = item["covered_paths"]
    with open(f"{stage}/{name}.json", "w", encoding="utf-8") as handle:
        handle.write(json.dumps(document, sort_keys=True) + "\n")
    os.chmod(f"{stage}/{name}.json", 0o600)
PY
```

The envelope builder above is **not** a coverage claim and **not** the parser:
the shipping parsers are the only authority, and they are invoked below on the
**installed root-owned** files. Install each staged envelope root-owned and mode
`0600`:

```bash
set -euo pipefail
export MD0_MEMBERS
for NAME in mdadm backup $(for DEVICE in $MD0_MEMBERS; do printf 'smart.%s ' "$(/usr/bin/basename "$DEVICE")"; done); do
  /bin/sudo -n /usr/bin/install -m 600 -o root -g root "$STAGE/$NAME.json" "$EVID_ROOT/$RUN_STAMP-$NAME.json"
  test "$(stat -c '%u:%g' "$EVID_ROOT/$RUN_STAMP-$NAME.json")" = "0:0"
  test "$(stat -c '%a' "$EVID_ROOT/$RUN_STAMP-$NAME.json")" = "600"
done
MDADM_EVIDENCE="$EVID_ROOT/$RUN_STAMP-mdadm.json"
BACKUP_EVIDENCE="$EVID_ROOT/$RUN_STAMP-backup.json"
SMART_A_DEVICE="$(printf '%s\n' "$MD0_MEMBERS" | /usr/bin/sed -n 1p)"
SMART_B_DEVICE="$(printf '%s\n' "$MD0_MEMBERS" | /usr/bin/sed -n 2p)"
SMART_A="$EVID_ROOT/$RUN_STAMP-smart.$(/usr/bin/basename "$SMART_A_DEVICE").json"
SMART_B="$EVID_ROOT/$RUN_STAMP-smart.$(/usr/bin/basename "$SMART_B_DEVICE").json"
```

Now run the **unchanged shipping parsers** against those descriptor-bound files
through the real `EvidencePolicy`, so the same checks the installer will run
(owner/mode/argv/subject/hostname/freshness/coverage) are proven now and the
parser is genuinely executed — not merely named in prose:

```bash
set -euo pipefail
export MDADM_EVIDENCE BACKUP_EVIDENCE SMART_A_DEVICE SMART_B_DEVICE SMART_A SMART_B HOST_NAME CAPTURED_AT ARRAY_DEVICE PGDATA_HOST COLD_CONTAINER_PATH STAGE
/home/nwm/NWM/.venv/bin/python <<'PY'
import json, os
from datetime import UTC, datetime
from pathlib import Path
from packages.common.node27_cold_tablespace_evidence import parse_backup_inventory
from packages.common.node27_pgdata_evidence import (
    EvidencePolicy,
    parse_mdadm_evidence,
    parse_smart_evidence,
)
stage = os.environ["STAGE"]
external = sorted(
    {line.split("|", 1)[1].strip() for line in open(f"{stage}/external-targets.txt", encoding="utf-8") if "|" in line}
)
targets = tuple(sorted(set(external) | {os.environ["COLD_CONTAINER_PATH"]}))
mdadm = Path(os.environ["MDADM_EVIDENCE"])
backup = Path(os.environ["BACKUP_EVIDENCE"])
smart_a = Path(os.environ["SMART_A"])
smart_b = Path(os.environ["SMART_B"])
policy = EvidencePolicy(
    expected_hostname=os.environ["HOST_NAME"],
    array_device=os.environ["ARRAY_DEVICE"],
    max_age_seconds=900,
    expected_uid=0,
    approved_modes=(0o600,),
    mdadm_argv=("/usr/sbin/mdadm", "--detail", os.environ["ARRAY_DEVICE"]),
    smartctl_prefix=("/usr/sbin/smartctl",),
    backup_argv=("/usr/local/sbin/nhms-backup-inventory", "--json"),
    expected_pgdata=os.environ["PGDATA_HOST"],
)
now = datetime.now(UTC)
raid = parse_mdadm_evidence(mdadm, policy=policy, now=now)
assert raid.healthy, raid.blockers
assert raid.members and len(raid.members) == 2, raid.members
assert raid.state in {"clean", "active", "active idle"}, raid.state
smart_a_obs = parse_smart_evidence(smart_a, device=os.environ["SMART_A_DEVICE"], policy=policy, now=now)
smart_b_obs = parse_smart_evidence(smart_b, device=os.environ["SMART_B_DEVICE"], policy=policy, now=now)
assert smart_a_obs.status == "PASS" and smart_b_obs.status == "PASS", (smart_a_obs.blockers, smart_b_obs.blockers)
backup_obs = parse_backup_inventory(backup, policy=policy, external_targets=targets, now=now)
assert backup_obs.complete, backup_obs.blockers
assert {os.environ["PGDATA_HOST"], *targets} <= set(backup_obs.covered_paths), backup_obs.missing_targets
print("root evidence passed:", raid.state, backup_obs.covered_paths)
PY
```

Envelope age is enforced by `captured_at` inside the installer, not by file
mtime, so G5 must **run this entire G2 subsection again** against a fresh
`$RUN_STAMP` capture (a second `EVID_ROOT` name) immediately before enforce —
never reuse the G2 files for enforce. 900 seconds covers capture-to-install, not
capture-to-rollback. If the backup producer is absent, exits non-zero, or its
`covered_paths` cannot include PGDATA plus every external target, stop — that is
the spec's PGDATA-only backup blocker and the installer refuses identically.
`parse_mdadm_evidence`, `parse_smart_evidence` and `parse_backup_inventory`
(executed above through the real `EvidencePolicy` on the root-owned installed
files) are the sole authority that re-checks owner/mode/argv/subject/hostname/
freshness from their own descriptors; the runbook never re-implements that
check, and `covered_paths` is never unioned with or replaced by a runbook list.

### G3 — Exact-SHA isolated oracle before any live mutation

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: historical G3 cold oracle; not a retirement prerequisite

```bash
set -euo pipefail
cd /home/nwm/NWM
test "$(git rev-parse HEAD)" = "$REVIEWED_SHA"
test -z "$(git status --porcelain)"
ORACLE_REPORT="$RUN_ROOT/receipts/isolated-oracle-$RUN_STAMP.json"
ORACLE_BRACKET="$RUN_ROOT/receipts/isolated-oracle-$RUN_STAMP.bracket"
PROBE_NAME="$(/home/nwm/NWM/.venv/bin/python -c 'from packages.common.node27_issue1895_probe import owned_probe_name, owned_probe_token; print(owned_probe_name(owned_probe_token()))')"
printf '%s' "$PROBE_NAME" | /usr/bin/grep -Eqx '^nhms-1892-probe-[0-9a-f]{8,32}$'
PROBE_PORT=55492
/usr/bin/docker inspect "$PROBE_NAME" >/dev/null 2>&1 && { echo "NO-GO: probe container name already exists" >&2; exit 1; }
PROBE_ROOT="/home/nwm/.nhms-1892-probe/$PROBE_NAME"
test ! -e "$PROBE_ROOT"
( exec 9<>"/dev/tcp/127.0.0.1/$PROBE_PORT" ) 2>/dev/null && { echo "NO-GO: probe port $PROBE_PORT is live" >&2; exit 1; }
_start="$(/usr/bin/date -u +%FT%T.%N%:z)"
rc=0
uv run --no-sync python scripts/probe_compressed_chunk_cold_tablespace.py \
  --mode isolated-cluster \
  --container-name "$PROBE_NAME" \
  --host-port "$PROBE_PORT" \
  --work-root "$PROBE_ROOT" \
  --output "$ORACLE_REPORT" || rc=$?
_end="$(/usr/bin/date -u +%FT%T.%N%:z)"
printf '%s\n%s\n%s\n' "$_start" "$_end" "$rc" > "$ORACLE_BRACKET"
test "$rc" -eq 0
/home/nwm/NWM/.venv/bin/python - "$ORACLE_REPORT" "$ORACLE_BRACKET" "$PROBE_NAME" "$PROBE_ROOT" <<'PY'
import sys
from pathlib import Path
from packages.common.compressed_chunk_cold_probe.report import parse_probe_report
from packages.common.compressed_chunk_cold_probe.types import OWNED_NAME_RE, PROBE_NAME_PREFIX
from packages.common.compressed_chunk_cold_residency import ACCEPTED_SEQUENCE_NAME
from packages.common.node27_issue1895_private_receipt import read_held_private_json, read_held_private_text
from packages.common.node27_issue1895_probe import assert_report_within_command_bracket, parse_bracket_instant
path, bracket, probe_name, probe_root = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
bracket_text = read_held_private_text(Path(bracket), label="G3 oracle bracket", stage="probe")
lines = [line.strip() for line in bracket_text.splitlines() if line.strip()]
assert len(lines) == 3 and lines[2] == "0", lines
assert OWNED_NAME_RE.fullmatch(probe_name), probe_name
assert Path(probe_root).name == probe_name and PROBE_NAME_PREFIX in Path(probe_root).name
_raw, payload, facts = read_held_private_json(Path(path), label="G3 oracle report", stage="probe")
report = parse_probe_report(payload)
assert report["status"] == "passed"
assert report["sequence"]["accepted"] == ACCEPTED_SEQUENCE_NAME
lifecycle = report["lifecycle"]
assert lifecycle["committed_move"]["reconciliation"] == "complete_target"
assert lifecycle["move_back"]["reconciliation"] == "complete_target"
assert lifecycle["move_back_residency"] == "all_source"
assert lifecycle["parity_unchanged_until_replay"] is True
cleanup = report["cleanup"]
assert cleanup["container_absent"] is True
assert cleanup["work_root_absent"] is True
assert cleanup["identity_bound"] is True
assert_report_within_command_bracket(
    report_mtime=facts["st_mtime_ns"] / 1_000_000_000,
    start=parse_bracket_instant(lines[0]),
    end=parse_bracket_instant(lines[1]),
)
print("oracle PASS:", report["status"])
PY
test "$PROBE_NAME" = "$(printf '%s' "$PROBE_NAME")"
/usr/bin/docker inspect "$PROBE_NAME" >/dev/null 2>&1 && { echo "NO-GO: probe container still exists" >&2; exit 1; }
test ! -e "$PROBE_ROOT"
```

The probe owns its isolation: it refuses the live container name `nhms-db`, live
PGDATA, and port `55432`; pins the image id/ref and PG 15.2 / TimescaleDB 2.10.2;
creates its own PGDATA and hot/cold paths under the owned work root; and removes
only resources it created. `$PROBE_NAME`, `$PROBE_PORT` and `$PROBE_ROOT` are this
window's owned, unique, non-production identities — never reuse a probe or
install name, port, or root from another issue's window. The owner name must
match `^nhms-1892-probe-[0-9a-f]{8,32}$` (the shipping `OWNED_NAME_RE`), the work
root must contain the probe prefix, and the port must be confirmed free before
the run. PASS is decided by the shipping `parse_probe_report` predicate (the same
owner the probe tests use), which machine-checks every required row, the accepted
sequence, and owned cleanup; the runbook never re-implements that predicate and
never invents `rows[].name` or non-existent cleanup keys. The probe report has no
`generated_at`/`head` fields, so the current-run binding here is the bracket
`rc=0` plus the report mtime after the command start marker and at or before
the post-command bracket close — never the bracket-file mtime (that file is
written after the report) and never an invented receipt field. The work-root
*basename* is the owned probe name (`PROBE_NAME_PREFIX` + hex token), not a
timestamp sitting under a prefixed parent. Cleanup is checked **only for this run's exact names**: `docker
inspect "$PROBE_NAME"` must fail and `test ! -e "$PROBE_ROOT"` must pass; no
prefix `grep` over all containers or global work-root listing is used. **The
historical #1892 receipt cannot satisfy this gate.**

Then re-check the engine and group contract inputs against the live cluster,
read-only, every command machine-asserted:

```bash
set -euo pipefail
cd /home/nwm/NWM
ENGINE_SQL="$(/usr/bin/docker exec nhms-db psql -U nhms -d nhms -tA -P pager=off -c \
  "SELECT current_setting('server_version'), (SELECT extversion FROM pg_extension WHERE extname='timescaledb')")"
uv run --no-sync python scripts/node27_issue1895_engine.py --row "$ENGINE_SQL"
rc=0
uv run --no-sync python scripts/node27_external_contract_snapshot.py --check || rc=$?
test "$rc" -eq 0 || { echo "NO-GO: external contract snapshot --check exit $rc (3=drift, 4=misalignment, 5=probe failure)" >&2; exit 1; }
set -a
. /home/nwm/NWM/infra/env/node27-timeseries-compression.env
set +a
: "${NODE27_TIMESERIES_COMPRESSION_LAG_SECONDS:?configured compression lag is required}"
CUTOFF_COUNT="$(uv run --no-sync python -m scripts.node27_issue1895_cutoff_count \
  --original "$ORIGINAL_CENSUS" --original-sha256 "$ORIGINAL_CENSUS_SHA256" --reviewed-sha "$REVIEWED_SHA")"
test "$CUTOFF_COUNT" = "$REQUIRE_COUNT" || { echo "NO-GO: cutoff count $CUTOFF_COUNT != $REQUIRE_COUNT" >&2; exit 1; }
TARGET_ABSENT="$(/usr/bin/docker exec nhms-db psql -U nhms -d nhms -tA -P pager=off -c \
  "SELECT spcname FROM pg_tablespace WHERE spcname='nhms_cold'")"
test -z "$TARGET_ABSENT" || { echo "NO-GO: nhms_cold already exists" >&2; exit 1; }
ATTACHED="$(/usr/bin/docker exec nhms-db psql -U nhms -d nhms -tA -P pager=off -c \
  "SELECT tablespace_name FROM _timescaledb_catalog.tablespace")"
test -z "$ATTACHED" || { echo "NO-GO: a tablespace is already attached" >&2; exit 1; }
```

The fresh admitted physical count must equal `REQUIRE_COUNT`; zero and bounded
surplus are mismatches, not GO receipts. Mixed/incomplete or drifted groups refuse.
The configured lag and cutoff must match the original; neither legacy nor third
tables may fill a missing narrow river population. The cutoff is not wall-clock
time. `node27_external_contract_snapshot.py --check` must exit `0` (exit `3` is
drift, `4` fixture misalignment, `5` probe-execution failure — all NO-GO for this
window, never a patch bump). `_timescaledb_catalog.tablespace` carries
`tablespace_name` (never `tablespace`). If `nhms_cold` already exists at this
point, that is partial topology: stop, do not install over it.

### G4 — Drain writers, then assemble the cold env

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: withdrawn G4 drain/env assembly; do not stop writers or provision cold env

Stop the six writer service/timer units plus the governance and replay lanes that
would otherwise fire during the container outage or write an eligible compressed
group. This is a drain, not an uninstall: the units stay quiesced until the
written preliminary GO in G8, or until a **pre-install no-mutation abort** — or
until the installer's own `reconcile()` produces a terminal rollback receipt —
authorizes restoration. After terminal `installed` there is **no** zero-group
installer rollback.

```bash
set -euo pipefail
cd /home/nwm/NWM
UNITS_ENABLE_STATE="$RUN_ROOT/env/timer-enablement-$RUN_STAMP.txt"
for UNIT in nhms-node27-autopipe.timer nhms-node27-timeseries-compression.timer \
            nhms-node27-timeseries-retention.timer nhms-node27-resource-governance.timer \
            nhms-node27-timeseries-compression-replay.service; do
  printf '%s %s\n' "$UNIT" "$(/usr/bin/systemctl --user show "$UNIT" -p UnitFileState --value 2>/dev/null || echo unknown)"
done > "$UNITS_ENABLE_STATE"
chmod 600 "$UNITS_ENABLE_STATE"
systemctl --user stop \
  nhms-node27-autopipe.service nhms-node27-autopipe.timer \
  nhms-node27-timeseries-compression.service nhms-node27-timeseries-compression.timer \
  nhms-node27-timeseries-retention.service nhms-node27-timeseries-retention.timer \
  nhms-node27-resource-governance.service nhms-node27-resource-governance.timer \
  nhms-node27-timeseries-compression-replay.service
for UNIT in nhms-node27-autopipe.service nhms-node27-autopipe.timer \
            nhms-node27-timeseries-compression.service nhms-node27-timeseries-compression.timer \
            nhms-node27-timeseries-retention.service nhms-node27-timeseries-retention.timer \
            nhms-node27-resource-governance.service nhms-node27-resource-governance.timer \
            nhms-node27-timeseries-compression-replay.service; do
  /usr/bin/systemctl --user show "$UNIT" -p UnitFileState -p ActiveState -p SubState -p Result
done > "$RUN_ROOT/receipts/quiescence-$RUN_STAMP.txt"
test "$(stat -c '%a' "$RUN_ROOT/receipts/quiescence-$RUN_STAMP.txt")" = "600"
/usr/bin/grep -c '^ActiveState=inactive$' "$RUN_ROOT/receipts/quiescence-$RUN_STAMP.txt" | /usr/bin/grep -qx 9
/usr/bin/grep -Ec '^SubState=(dead|waiting)$' "$RUN_ROOT/receipts/quiescence-$RUN_STAMP.txt" | /usr/bin/grep -qx 9
/usr/bin/grep -Ec '^Result=(success|n/a)$' "$RUN_ROOT/receipts/quiescence-$RUN_STAMP.txt" | /usr/bin/grep -qx 9
FAILED_UNITS="$(/usr/bin/systemctl --user --failed --no-legend)"
test -z "$(printf '%s\n' "$FAILED_UNITS" | /usr/bin/grep -E 'nhms-node27')"
for UNIT in nhms-node27-autopipe.service nhms-node27-autopipe.timer \
            nhms-node27-timeseries-compression.service nhms-node27-timeseries-compression.timer \
            nhms-node27-timeseries-retention.service nhms-node27-timeseries-retention.timer \
            nhms-node27-resource-governance.service nhms-node27-resource-governance.timer \
            nhms-node27-timeseries-compression-replay.service; do
  MAIN_PID="$(/usr/bin/systemctl --user show "$UNIT" -p MainPID --value)"
  test "$MAIN_PID" = "0" || { echo "NO-GO: $UNIT still has MainPID $MAIN_PID" >&2; exit 1; }
done
for LANE_LOCK in /tmp/autopipe.cron.lock /tmp/nhms-node27-timeseries-lifecycle.lock \
                 /tmp/nhms-node27-timeseries-cold-residency.lock; do
  if [ -e "$LANE_LOCK" ]; then
    /usr/bin/fuser -s "$LANE_LOCK" && { echo "NO-GO: $LANE_LOCK is held" >&2; exit 1; }
  fi
done
```

The six units above are exactly what the installer's own quiescence gate checks
(`systemctl --user show <unit> -p ActiveState -p SubState -p Result` for
`nhms-node27-autopipe.{service,timer}`,
`nhms-node27-timeseries-compression.{service,timer}`,
`nhms-node27-timeseries-retention.{service,timer}`: `ActiveState=inactive`,
`SubState` in `dead`/`waiting`, `Result` in `success`/`n/a` — the installer owns
this exact list in `WRITER_TIMER_UNITS`). Every stopped unit's
`UnitFileState`/`ActiveState`/`SubState`/`Result` is recorded — never
`is-enabled || echo masked` — because G8 restores by `UnitFileState`, not
inference. `$UNITS_ENABLE_STATE` is the only record of what to restore in G8 —
not memory, not the unit files. The governance timer is stopped because it audits
both filesystems at the 04:10 window and `nhms_cold` capacity must not be sampled
mid-install; the replay lane is stopped because it is a no-timer oneshot that
would otherwise be a second mutation entrypoint. Autopipe is stopped because it
can write new rows into a chunk window the movement is about to lock; the
lifecycle lock is the overlap backstop for everything else.

Then assemble the mode-0600 cold env from the existing private source, without
printing it, and observe the runtime identity through the shipping owner:

```bash
set -euo pipefail
cd /home/nwm/NWM
test -f infra/env/node27-cold-residency.env \
  || /usr/bin/install -m 600 infra/env/node27-cold-residency.example infra/env/node27-cold-residency.env
test "$(stat -c '%a' infra/env/node27-cold-residency.env)" = "600"
/usr/bin/grep -q '^DATABASE_URL=postgresql://' infra/env/node27-cold-residency.env
INSPECT_FORMAT='{"Mounts":{{json .Mounts}},"User":{{json .Config.User}}}'
/usr/bin/docker inspect --format "$INSPECT_FORMAT" nhms-db > "$RUN_ROOT/env/runtime-projection.json"
chmod 600 "$RUN_ROOT/env/runtime-projection.json"
export RUNTIME_PROJECTION="$RUN_ROOT/env/runtime-projection.json"
RUNNER_UID_GID="$(/home/nwm/NWM/.venv/bin/python - "$RUNTIME_PROJECTION" <<'PY'
import sys
from pathlib import Path
from packages.common.compressed_chunk_cold_target import parse_container_exec_user
from packages.common.node27_issue1895_private_receipt import read_held_private_json
_raw, projection, _facts = read_held_private_json(Path(sys.argv[1]), label="G4 runtime projection", stage="env")
identity = parse_container_exec_user(projection["User"])
print(f"{identity.uid} {identity.gid}")
PY
)"
RUNTIME_UID="${RUNNER_UID_GID%% *}"
RUNTIME_GID="${RUNNER_UID_GID##* }"
test -n "$RUNTIME_UID" && test -n "$RUNTIME_GID"
export RUNTIME_UID RUNTIME_GID
```

`Config.User` is parsed **only** by the shipping
`parse_container_exec_user` on the exact `INSPECT_FORMAT` projection (the
committed constant `{"Mounts":{{json .Mounts}},"User":{{json .Config.User}}}`),
never by a hand-written grep, never by a bare `{{.Config.User}}` inspect, and
never by a historical pair (§4.3.3's `1005:1005` is history, not identity). A
name, a UID-only pair, root, or an out-of-range component refuses inside the
shipping parser before any output reaches a variable. The projection file is
mode-0600 and carries the `Mounts` field too, so the pair that authorizes the
writability probe is the pair the container was serving the bind with. This
inspection is deliberately **not** the full target inspector: no cold-bind or
`test -w` requirement is applied before the install has created the target.

Fill exactly these keys in `infra/env/node27-cold-residency.env` — edit it in
place, never re-copy the example over the deployed file, and never echo the file:

| Key | Value in this window |
|-----|----------------------|
| `DATABASE_URL` | unchanged from the existing private writer-role source: never re-typed, printed, or copied into any artifact |
| `NODE27_COLD_RESIDENCY_COLD_RESERVE_BYTES` | `$COLD_RESERVE` (= `E`) |
| `NODE27_COLD_RESIDENCY_WAL_RESERVE_BYTES` | `$WAL_RESERVE` (= `E`) |
| `NODE27_COLD_RESIDENCY_PER_TICK_BOUND` | `1` |
| `NODE27_COLD_RESIDENCY_CONTAINER_EXEC_UID` | `$RUNTIME_UID`, freshly observed |
| `NODE27_COLD_RESIDENCY_CONTAINER_EXEC_GID` | `$RUNTIME_GID`, freshly observed |
| `NODE27_COLD_RESIDENCY_RECEIPT_PATH` | overridden per invocation in G6; the file value stays the lane default |
| `NODE27_COLD_RESIDENCY_DEVICE_IDENTITY` | **unset** until after G5; then `RUNNER_DEVICE_IDENTITY` only |

> **Retired env names (#3146).** No code, wrapper or template reads the
> `NODE27_COLD_RESIDENCY_*` keys named here any more; the cold-residency lane they configured is
> retired. They are kept only as the record of this superseded procedure; do not set them.

Neither reserve, the bound, the UID/GID pair, nor the device identity has a
Python, wrapper, or example-template default. The installer's `--recovery-path`
authority file is authored only by the installer itself, mode 0600, inside
`$RUN_ROOT/env`.

Fill the reserve/bound/UID/GID keys with the checked-in rewrite owner
`scripts/node27_issue1895_env_rewrite.py`. That owner preserves comments, blank
lines, commented/unassigned optional keys, and unrelated assignments; copies
`DATABASE_URL` byte-for-byte (never printed); refuses duplicates and a
pre-assigned device identity; and publishes through a mode-0600 no-clobber
atomic replace:

```bash
set -euo pipefail
cd /home/nwm/NWM
uv run --no-sync python scripts/node27_issue1895_env_rewrite.py \
  --path /home/nwm/NWM/infra/env/node27-cold-residency.env \
  --cold-reserve-bytes "$COLD_RESERVE" \
  --wal-reserve-bytes "$WAL_RESERVE" \
  --per-tick-bound 1 \
  --container-exec-uid "$RUNTIME_UID" \
  --container-exec-gid "$RUNTIME_GID"
test "$(stat -c '%a' infra/env/node27-cold-residency.env)" = "600"
set -a
. infra/env/node27-cold-residency.env
set +a
test "$NODE27_COLD_RESIDENCY_COLD_RESERVE_BYTES" = "$COLD_RESERVE"
test "$NODE27_COLD_RESIDENCY_WAL_RESERVE_BYTES" = "$WAL_RESERVE"
test "$NODE27_COLD_RESIDENCY_PER_TICK_BOUND" = "1"
test -z "${NODE27_COLD_RESIDENCY_DEVICE_IDENTITY:-}"
```

`set -a; . file; set +a` is the only way the DSN leaves the private file — it
never passes through argv, `ps`, `set -x`, a log, or an artifact. The device
identity key stays unassigned here because the path does not exist yet; G5 fills
it **after** the install, from the runner-lane observer only.

Verify the sequential budget before anything can launch:

```bash
set -euo pipefail
cd /home/nwm/NWM
rc=0
uv run --no-sync python scripts/node27_timeseries_budget_preflight.py \
  --compression-env /home/nwm/NWM/infra/env/node27-timeseries-compression.env \
  --cold-env /home/nwm/NWM/infra/env/node27-cold-residency.env --check || rc=$?
test "$rc" -eq 0 || { echo "NO-GO: sequential budget preflight --check exit $rc" >&2; exit 1; }
uv run --no-sync python scripts/node27_timeseries_budget_preflight.py \
  --compression-env /home/nwm/NWM/infra/env/node27-timeseries-compression.env \
  --cold-env /home/nwm/NWM/infra/env/node27-cold-residency.env \
  --lane cold --format assembly > "$RUN_ROOT/receipts/budget-$RUN_STAMP.txt" || { echo "NO-GO: assembly output failed" >&2; exit 1; }
chmod 600 "$RUN_ROOT/receipts/budget-$RUN_STAMP.txt"
/usr/bin/grep -qx '3900,3901,7842,3600000,3600000,4' "$RUN_ROOT/receipts/budget-$RUN_STAMP.txt" || {
  echo "NO-GO: assembly line drifted" >&2; exit 1; }
/usr/bin/grep -qx 'TimeoutStartSec=7842' /usr/lib/systemd/user/nhms-node27-timeseries-compression.service || {
  echo "NO-GO: installed TimeoutStartSec drifted" >&2; exit 1; }
```

The assembly line is `compression_wall,cold_wall,service_wall,compression_statement_ms,cold_statement_ms,compression_bound`;
it must match the installed `TimeoutStartSec` declaration. A larger catch-up
window requires the matching drop-in installed **first** — the preflight
validates declarations and cannot introspect `TimeoutStartSec`.

### G5 — Install through the #1894 installer (the sole mutation entrypoint)

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: withdrawn G5 installer; no mutation authorized, preserve unexpected existing state

> **FORBIDDEN PATH.** The historical §4.3.3 "Recreating the `nhms-db` container
> (mount-critical)" recipe, the bare `docker run` block inside it, and the
> generic `node-27-database-container-operations` recreate procedure are **not**
> entrypoints for this cold bind, this install, or any rollback of it. They prove
> no container-config equivalence, they carry `ghdc` residue mounts, they
> snapshot no private recovery authority, and they bind no evidence, capacity,
> identity, or no-attach gate. Do not copy, adapt, or "hand-verify" them here:
> using them for the cold bind is a fatal trigger row, not a shortcut. The
> historical recipe remains in this file for unrelated container recreation;
> it is never a cold-bind entrypoint.

Observe the two device identities. They are deliberately different fields, taken
at different times, by different owners, and are never copied into each other:

| Name | Owner function | Format | Observed | Feeds |
|------|----------------|--------|----------|-------|
| `INSTALLER_DEVICE_IDENTITY` | `packages.common.node27_cold_tablespace_host.inspect_host_path()` | `major:minor:mount-id:source` | before install, absent production child | installer `--expected-device-identity` only |
| `RUNNER_DEVICE_IDENTITY` | `packages.common.compressed_chunk_cold_target.inspect_host_path()` | `st_dev:st_ino` | only after the path exists | `NODE27_COLD_RESIDENCY_DEVICE_IDENTITY` only |

They may legitimately differ; assigning one field to the other is a drift NO-GO.

```bash
set -euo pipefail
cd /home/nwm/NWM
test ! -e /data/GHDC/nhms-cold-tablespace || { echo "NO-GO: pre-install child exists" >&2; exit 1; }
INSTALLER_DEVICE_IDENTITY="$(uv run --no-sync python scripts/node27_cold_identity_observe.py installer | /usr/bin/awk '{print $2}')"
printf '%s' "$INSTALLER_DEVICE_IDENTITY" | /usr/bin/grep -Eqx '^[0-9]+:[0-9]+:[0-9]+:.+$' || {
  echo "NO-GO: installer identity format is wrong" >&2; exit 1; }
export INSTALLER_DEVICE_IDENTITY
RUNNER_DEVICE_IDENTITY=""    # observable only after the installer creates the path
```

The observation runs the shipped observer, not a shell re-implementation, in a
disposable process with no database or Docker socket: mount and inode are only
meaningful on the Linux `/proc/self/mountinfo` the installer itself parses, and
the observer needs no credentials. It asserts the absent child: an `exists=True`
result means topology already exists, which is a partial-topology NO-GO rather
than something to install over. There is **no `docker run` in this section**: the
observer runs on the host against the same mountinfo the installer parses, so it
cannot diverge from the installer's own observation.

Build the installer argv once as an array, so dry-run and enforce are provably
the same procedure:

```bash
set -euo pipefail
cd /home/nwm/NWM
set -a
. /home/nwm/NWM/infra/env/node27-cold-residency.env      # DATABASE_URL, never echoed
set +a
INSTALL_ARGS=(
  --head-sha "$REVIEWED_SHA"
  --expected-uid "$RUNTIME_UID"
  --expected-gid "$RUNTIME_GID"
  --expected-mode 0700
  --expected-device-identity "$INSTALLER_DEVICE_IDENTITY"
  --install-required-bytes "$INSTALL_REQUIRED"
  --rollback-headroom-bytes "$ROLLBACK_HEADROOM"
  --evidence-hostname "$HOST_NAME"
  --array-device "$ARRAY_DEVICE"
  --evidence-max-age-seconds 900
  --evidence-owner-uid 0
  --evidence-approved-mode 0600
  --pgdata-path "$PGDATA_HOST"
  --mdadm-bin /usr/sbin/mdadm
  --smartctl-bin /usr/sbin/smartctl
  --backup-inventory-bin /usr/local/sbin/nhms-backup-inventory
  --mdadm-evidence "$MDADM_EVIDENCE"
  --smart-evidence "$SMART_A_DEVICE=$SMART_A"
  --smart-evidence "$SMART_B_DEVICE=$SMART_B"
  --backup-evidence "$BACKUP_EVIDENCE"
)
DRY_RECEIPT="$RUN_ROOT/receipts/installer-dryrun-$RUN_STAMP.json"
_start="$(/usr/bin/date -u +%FT%T.%N%:z)"
rc=0
uv run --no-sync python scripts/node27_cold_tablespace_install.py \
  --receipt-path "$DRY_RECEIPT" \
  --recovery-path "$RUN_ROOT/env/installer-recovery-dryrun-$RUN_STAMP.private" \
  "${INSTALL_ARGS[@]}" || rc=$?
_end="$(/usr/bin/date -u +%FT%T.%N%:z)"
printf '%s\n%s\n%s\n' "$_start" "$_end" "$rc" > "$DRY_RECEIPT.bracket"
test "$rc" -eq 0 || { echo "NO-GO: installer dry-run exit $rc" >&2; exit 1; }
stat -c '%a' "$DRY_RECEIPT" | /usr/bin/grep -qx 600
/home/nwm/NWM/.venv/bin/python - "$DRY_RECEIPT" "$REVIEWED_SHA" "$DRY_RECEIPT.bracket" <<'PY'
import sys
from datetime import UTC, datetime
from pathlib import Path
from packages.common.node27_issue1895_private_receipt import read_held_private_json, read_held_private_text
path, head, bracket = sys.argv[1], sys.argv[2], sys.argv[3]
bracket_text = read_held_private_text(Path(bracket), label="G5 installer bracket", stage="census")
lines = [line.strip() for line in bracket_text.splitlines() if line.strip()]
assert len(lines) == 3 and lines[2] == "0", lines
start_str, end_str = lines[0], lines[1]
def _utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
_raw, document, _facts = read_held_private_json(Path(path), label="G5 installer receipt", stage="census")
generated = _utc(document["generated_at"])
assert document["schema_version"] == "1.0"
assert document["mode"] == "dry-run" and document["outcome"] == "dry_run"
assert document["state"] == "preflight"
assert document["head_sha"] == head
assert _utc(start_str) <= generated <= _utc(end_str) and (datetime.now(UTC) - generated).total_seconds() <= 900
assert document["identity"]["kind"] == "production"
assert document["identity"]["container_name"] == "nhms-db"
assert document["identity"]["host_path"] == "/data/GHDC/nhms-cold-tablespace"
assert document["identity"]["container_path"] == "/home/postgres/pgdata/tablespaces/nhms_cold"
assert document["identity"]["tablespace"] == "nhms_cold"
assert document["path"]["device_identity"] is None, document["path"]["device_identity"]
assert document["path"]["exists"] is False, document["path"]
assert document["evidence"]["health"]["healthy"] is True, document["evidence"]["health"]["blockers"]
assert document["evidence"]["backup"]["complete"] is True, document["evidence"]["backup"]["missing_targets"]
assert document["evidence"]["capacity"]["approved"] is True, document["evidence"]["capacity"]["blockers"]
assert document["readback"]["hypertable_attached"] is False
assert document["readback"]["new_chunk_tablespace"] == "pg_default"
assert document["authority"]["state"] == "closed" and document["authority"]["path_present"] is False
assert not document["blockers"], document["blockers"]
PY
```

The dry-run outcome must be `dry_run` (a complete matching topology reports
`already_ready` instead, which means the cold bind already exists — stop, this
window has no authority to adopt it). `no_go` stops the window. The receipt
binder above reads only real installer-schema fields: `mode`/`outcome`/`state`,
`identity`, `path` (which carries **`device_identity: null` when the path is
absent** — never a `host_path[:0]` tautology), `evidence.health/backup/capacity`,
`readback` and `authority` — there is no `groups_moved` anywhere in the
installer receipt, and no `--database-url` appears in any argv here: the DSN
stays in the sourced private env.

Then, in the same window, **re-capture G2 root evidence** (fresh capture, unique
`-2` paths, `<= 900` seconds old — never reuse the G2 files) and run exactly one
`--enforce` invocation with the same argv plus `--enforce`. The DSN is only ever
sourced from the private env; it is never passed as `--database-url`:

```bash
set -euo pipefail
cd /home/nwm/NWM
EVID_STAMP2="$(/usr/bin/date -u +%Y%m%dT%H%M%SZ)"
STAGE2="$RUN_ROOT/evidence/stage-$EVID_STAMP2"
mkdir -p "$STAGE2"; chmod 700 "$STAGE2"
for PRODUCER in /usr/sbin/mdadm /usr/sbin/smartctl /usr/local/sbin/nhms-backup-inventory; do
  test -x "$PRODUCER" || { echo "NO-GO: production evidence producer $PRODUCER is absent" >&2; exit 1; }
done
CAPTURED_AT2="$(/usr/bin/date -u +%FT%TZ)"
/bin/sudo -n /usr/sbin/mdadm --detail "$ARRAY_DEVICE" > "$STAGE2/mdadm.raw"
test -s "$STAGE2/mdadm.raw"
/bin/sudo -n /usr/sbin/smartctl -H "$SMART_A_DEVICE" > "$STAGE2/smart.$(/usr/bin/basename "$SMART_A_DEVICE").raw"
test -s "$STAGE2/smart.$(/usr/bin/basename "$SMART_A_DEVICE").raw"
/bin/sudo -n /usr/sbin/smartctl -H "$SMART_B_DEVICE" > "$STAGE2/smart.$(/usr/bin/basename "$SMART_B_DEVICE").raw"
test -s "$STAGE2/smart.$(/usr/bin/basename "$SMART_B_DEVICE").raw"
/bin/sudo -n /usr/local/sbin/nhms-backup-inventory --json > "$STAGE2/backup.json"
test -s "$STAGE2/backup.json"
EXTERNAL_RC2=0
/usr/bin/docker exec nhms-db psql -U nhms -d nhms -tA -F'|' -P pager=off -c \
  "SELECT spcname, pg_tablespace_location(oid) AS location FROM pg_tablespace WHERE pg_tablespace_location(oid) <> '' ORDER BY location, spcname" \
  > "$STAGE2/external-targets.txt" || EXTERNAL_RC2=$?
test "$EXTERNAL_RC2" -eq 0 || { echo "NO-GO: external tablespace query failed" >&2; exit 1; }
export STAGE2 CAPTURED_AT2 HOST_NAME ARRAY_DEVICE PGDATA_HOST COLD_CONTAINER_PATH
/home/nwm/NWM/.venv/bin/python <<'PY'
import json, os
stage = os.environ["STAGE2"]
mdadm_output = open(f"{stage}/mdadm.raw", encoding="utf-8").read()
members = []
for line in mdadm_output.splitlines():
    fields = line.split()
    if len(fields) >= 6 and all(item.isdigit() for item in fields[:4]) and fields[-1].startswith("/dev/"):
        assert "active sync" in " ".join(fields[4:-1]).lower(), f"member {fields[-1]} is not active sync"
        members.append(fields[-1])
assert sorted(members) == sorted(set(members)) and len(members) == 2, members
external = sorted(
    {line.split("|", 1)[1].strip() for line in open(f"{stage}/external-targets.txt", encoding="utf-8") if "|" in line}
)
targets = sorted(set(external) | {os.environ["COLD_CONTAINER_PATH"]})
backup_text = open(f"{stage}/backup.json", encoding="utf-8").read()
backup_document = json.loads(backup_text)
covered = list(backup_document["covered_paths"])
missing = [item for item in (os.environ["PGDATA_HOST"], *targets) if item not in covered]
assert not missing, f"producer did not cover: {missing}"
envelopes = {
    "mdadm": {
        "argv": ["/usr/sbin/mdadm", "--detail", os.environ["ARRAY_DEVICE"]],
        "subject": {"array_device": os.environ["ARRAY_DEVICE"], "members": sorted(members)},
        "output": mdadm_output,
    },
    "backup": {
        "argv": ["/usr/local/sbin/nhms-backup-inventory", "--json"],
        "subject": {"pgdata": os.environ["PGDATA_HOST"], "external_pg_tblspc_targets": targets},
        "output": backup_text,
        "covered_paths": covered,
    },
}
for device in members:
    token = device.rsplit("/", 1)[-1]
    envelopes[f"smart.{token}"] = {
        "argv": ["/usr/sbin/smartctl", "-H", device],
        "subject": {"device": device},
        "output": open(f"{stage}/smart.{token}.raw", encoding="utf-8").read(),
    }
for name, item in envelopes.items():
    assert item["output"].strip(), f"empty output for {name}"
    document = {
        "schema_version": "1.0",
        "captured_at": os.environ["CAPTURED_AT2"],
        "hostname": os.environ["HOST_NAME"],
        "command": {"argv": item["argv"]},
        "subject": item["subject"],
        "output": item["output"],
    }
    if "covered_paths" in item:
        document["covered_paths"] = item["covered_paths"]
    with open(f"{stage}/{name}.json", "w", encoding="utf-8") as handle:
        handle.write(json.dumps(document, sort_keys=True) + "\n")
    os.chmod(f"{stage}/{name}.json", 0o600)
PY
/bin/sudo -n /usr/bin/install -m 600 -o root -g root "$STAGE2/mdadm.json" "$EVID_ROOT/$EVID_STAMP2-mdadm.json"
/bin/sudo -n /usr/bin/install -m 600 -o root -g root "$STAGE2/backup.json" "$EVID_ROOT/$EVID_STAMP2-backup.json"
for DEVICE in "$SMART_A_DEVICE" "$SMART_B_DEVICE"; do
  /bin/sudo -n /usr/bin/install -m 600 -o root -g root \
    "$STAGE2/smart.$(/usr/bin/basename "$DEVICE").json" \
    "$EVID_ROOT/$EVID_STAMP2-smart.$(/usr/bin/basename "$DEVICE").json"
done
export MDADM_EVIDENCE="$EVID_ROOT/$EVID_STAMP2-mdadm.json"
export BACKUP_EVIDENCE="$EVID_ROOT/$EVID_STAMP2-backup.json"
export SMART_A="$EVID_ROOT/$EVID_STAMP2-smart.$(/usr/bin/basename "$SMART_A_DEVICE").json"
export SMART_B="$EVID_ROOT/$EVID_STAMP2-smart.$(/usr/bin/basename "$SMART_B_DEVICE").json"
for F in "$MDADM_EVIDENCE" "$BACKUP_EVIDENCE" "$SMART_A" "$SMART_B"; do
  test "$(stat -c '%u:%g %a' "$F")" = "0:0 600" || { echo "NO-GO: evidence ownership/mode drifted: $F" >&2; exit 1; }
done
export STAGE="$STAGE2"
export CAPTURED_AT="$CAPTURED_AT2"
```

**This re-capture must run its parser check again exactly as G2 does** (same
`EvidencePolicy` fence) before the enforce below:

```bash
set -euo pipefail
export MDADM_EVIDENCE BACKUP_EVIDENCE SMART_A_DEVICE SMART_B_DEVICE SMART_A SMART_B HOST_NAME CAPTURED_AT2 ARRAY_DEVICE PGDATA_HOST COLD_CONTAINER_PATH STAGE
/home/nwm/NWM/.venv/bin/python <<'PY'
import json, os
from datetime import UTC, datetime
from pathlib import Path
from packages.common.node27_cold_tablespace_evidence import parse_backup_inventory
from packages.common.node27_pgdata_evidence import (
    EvidencePolicy,
    parse_mdadm_evidence,
    parse_smart_evidence,
)
stage = os.environ["STAGE"]
external = sorted(
    {line.split("|", 1)[1].strip() for line in open(f"{stage}/external-targets.txt", encoding="utf-8") if "|" in line}
)
targets = tuple(sorted(set(external) | {os.environ["COLD_CONTAINER_PATH"]}))
policy = EvidencePolicy(
    expected_hostname=os.environ["HOST_NAME"],
    array_device=os.environ["ARRAY_DEVICE"],
    max_age_seconds=900,
    expected_uid=0,
    approved_modes=(0o600,),
    mdadm_argv=("/usr/sbin/mdadm", "--detail", os.environ["ARRAY_DEVICE"]),
    smartctl_prefix=("/usr/sbin/smartctl",),
    backup_argv=("/usr/local/sbin/nhms-backup-inventory", "--json"),
    expected_pgdata=os.environ["PGDATA_HOST"],
)
now = datetime.now(UTC)
raid = parse_mdadm_evidence(Path(os.environ["MDADM_EVIDENCE"]), policy=policy, now=now)
assert raid.healthy and len(raid.members) == 2, raid.blockers
assert parse_smart_evidence(Path(os.environ["SMART_A"]), device=os.environ["SMART_A_DEVICE"], policy=policy, now=now).status == "PASS"
assert parse_smart_evidence(Path(os.environ["SMART_B"]), device=os.environ["SMART_B_DEVICE"], policy=policy, now=now).status == "PASS"
backup_obs = parse_backup_inventory(Path(os.environ["BACKUP_EVIDENCE"]), policy=policy, external_targets=targets, now=now)
assert backup_obs.complete and {os.environ["PGDATA_HOST"], *targets} <= set(backup_obs.covered_paths), backup_obs.missing_targets
print("G5 root evidence passed")
PY
```

Then the single enforce invocation — INSTALL_ARGS is rebuilt here so it carries
the fresh `-2` evidence paths (never the dry-run paths):

```bash
set -euo pipefail
cd /home/nwm/NWM
ENFORCE_RECEIPT="$RUN_ROOT/receipts/installer-enforce-$RUN_STAMP.json"
ENFORCE_AUTHORITY="$RUN_ROOT/env/installer-recovery-enforce-$RUN_STAMP.private"
INSTALL_ARGS=(
  --head-sha "$REVIEWED_SHA"
  --expected-uid "$RUNTIME_UID"
  --expected-gid "$RUNTIME_GID"
  --expected-mode 0700
  --expected-device-identity "$INSTALLER_DEVICE_IDENTITY"
  --install-required-bytes "$INSTALL_REQUIRED"
  --rollback-headroom-bytes "$ROLLBACK_HEADROOM"
  --evidence-hostname "$HOST_NAME"
  --array-device "$ARRAY_DEVICE"
  --evidence-max-age-seconds 900
  --evidence-owner-uid 0
  --evidence-approved-mode 0600
  --pgdata-path "$PGDATA_HOST"
  --mdadm-bin /usr/sbin/mdadm
  --smartctl-bin /usr/sbin/smartctl
  --backup-inventory-bin /usr/local/sbin/nhms-backup-inventory
  --mdadm-evidence "$MDADM_EVIDENCE"
  --smart-evidence "$SMART_A_DEVICE=$SMART_A"
  --smart-evidence "$SMART_B_DEVICE=$SMART_B"
  --backup-evidence "$BACKUP_EVIDENCE"
)
START_TIME="$(/usr/bin/date -u +%FT%T.%N%:z)"
rc=0
uv run --no-sync python scripts/node27_cold_tablespace_install.py \
  --enforce \
  --receipt-path "$ENFORCE_RECEIPT" \
  --recovery-path "$ENFORCE_AUTHORITY" \
  "${INSTALL_ARGS[@]}" || rc=$?
_end="$(/usr/bin/date -u +%FT%T.%N%:z)"
printf '%s\n%s\n%s\n' "$START_TIME" "$_end" "$rc" > "$ENFORCE_RECEIPT.bracket"
test "$rc" -eq 0 || { echo "NO-GO: installer enforce exit $rc" >&2; exit 1; }
stat -c '%a' "$ENFORCE_RECEIPT" | /usr/bin/grep -qx 600
if [ -e "$ENFORCE_AUTHORITY" ]; then
  stat -c '%a' "$ENFORCE_AUTHORITY" | /usr/bin/grep -qx 600 || { echo "NO-GO: authority mode not 0600" >&2; exit 1; }
fi
test ! -e "$ENFORCE_AUTHORITY" || { echo "NO-GO: terminal installed must have removed the authority" >&2; exit 1; }
/home/nwm/NWM/.venv/bin/python - "$ENFORCE_RECEIPT" "$REVIEWED_SHA" "$ENFORCE_RECEIPT.bracket" <<'PY'
import sys
from datetime import UTC, datetime
from pathlib import Path
from packages.common.node27_issue1895_private_receipt import read_held_private_json, read_held_private_text
path, head, bracket = sys.argv[1], sys.argv[2], sys.argv[3]
bracket_text = read_held_private_text(Path(bracket), label="G5 enforce bracket", stage="census")
lines = [line.strip() for line in bracket_text.splitlines() if line.strip()]
assert len(lines) == 3 and lines[2] == "0", lines
def _utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
_raw, document, _facts = read_held_private_json(Path(path), label="G5 enforce receipt", stage="census")
generated = _utc(document["generated_at"])
assert document["mode"] == "enforce" and document["outcome"] == "installed"
assert document["state"] == "installed"
assert document["head_sha"] == head
assert _utc(lines[0]) <= generated <= _utc(lines[1]) and (datetime.now(UTC) - generated).total_seconds() <= 900
assert document["ownership"]["catalog_created"] is True
assert document["ownership"]["installer_container_created"] is True
assert document["ownership"]["recovery_authority"] is False
assert document["authority"]["state"] == "closed" and document["authority"]["path_present"] is False
assert document["rollback"]["attempted"] is False
assert document["readback"]["approved"] is True, document["readback"]
assert document["readback"]["catalog_location"] == "/home/postgres/pgdata/tablespaces/nhms_cold"
assert document["readback"]["container_bind"] == "/data/GHDC/nhms-cold-tablespace"
assert document["readback"]["container_writable"] is True
assert document["readback"]["hypertable_attached"] is False
assert document["readback"]["new_chunk_tablespace"] == "pg_default"
PY
```

A terminal `installed` receipt is the **end of rollback**: the installer already
closed and durably removed the recovery authority (verified by the `test ! -e`
above), so there is no `groups_moved=0` rollback option later. Any trigger after
this — including a post-install pre-movement failure with zero groups moved —
stops later work and preserves the installed topology.

Independently prove the topology the receipt claims — every "must print 0" is a
machine assertion, never a comment:

```bash
set -euo pipefail
MOUNT_CHECK="$(/usr/bin/docker inspect nhms-db --format '{{json .Mounts}}')"
printf '%s\n' "$MOUNT_CHECK" | /usr/bin/grep -q '"Source":"/data/GHDC/nhms-cold-tablespace"' || {
  echo "NO-GO: cold bind missing from live mounts" >&2; exit 1; }
COLD_TBLSPC="$(/usr/bin/docker exec nhms-db psql -U nhms -d nhms -tA -P pager=off -c \
  "SELECT spcname || '|' || pg_tablespace_location(oid) FROM pg_tablespace WHERE spcname='nhms_cold'")"
printf '%s\n' "$COLD_TBLSPC" | /usr/bin/grep -Eqx 'nhms_cold\|/home/postgres/pgdata/tablespaces/nhms_cold' || {
  echo "NO-GO: catalog location mismatch: $COLD_TBLSPC" >&2; exit 1; }
ATTACHED_COUNT="$(/usr/bin/docker exec nhms-db psql -U nhms -d nhms -tA -P pager=off -c \
  "SELECT count(*) FROM _timescaledb_catalog.tablespace")"
test "$ATTACHED_COUNT" = "0" || { echo "NO-GO: $ATTACHED_COUNT tablespace attachments" >&2; exit 1; }
DEFAULT_PLACEMENT="$(/usr/bin/docker exec nhms-db psql -U nhms -d nhms -tA -P pager=off -c \
  "SELECT bool_and(reltablespace = 0) FROM pg_class WHERE relname IN ('river_timeseries','forcing_station_timeseries')")"
test "$DEFAULT_PLACEMENT" = "t" || { echo "NO-GO: business hypertable default placement drifted" >&2; exit 1; }
test "$(stat -c '%u:%g %a' /data/GHDC/nhms-cold-tablespace)" = "$RUNTIME_UID:$RUNTIME_GID 700" || {
  echo "NO-GO: host path owner/mode drifted" >&2; exit 1; }
RUNNER_DEVICE_IDENTITY="$(uv run --no-sync python scripts/node27_cold_identity_observe.py runner | /usr/bin/awk '{print $2}')"
printf '%s' "$RUNNER_DEVICE_IDENTITY" | /usr/bin/grep -Eqx '^[0-9]+:[0-9]+$' || {
  echo "NO-GO: runner identity format is wrong" >&2; exit 1; }
test "$RUNNER_DEVICE_IDENTITY" != "$INSTALLER_DEVICE_IDENTITY" || {
  echo "NO-GO: runner and installer identities are identical" >&2; exit 1; }
export RUNNER_DEVICE_IDENTITY
/usr/bin/docker exec nhms-db test -w /home/postgres/pgdata/tablespaces/nhms_cold || {
  echo "NO-GO: cold container path is not writable" >&2; exit 1; }
```

Then write the runner-side identity and the live cold lag into the env
file through the same lossless rewrite owner G4 used. Comments, blanks,
commented optional keys, unrelated assignments and `DATABASE_URL` bytes stay;
`NODE27_COLD_RESIDENCY_DEVICE_IDENTITY` and
`NODE27_COLD_RESIDENCY_LAG_SECONDS` (both retired names since #3146: nothing reads them any more) are
inserted once. The lag is the already
sourced live `NODE27_TIMESERIES_COMPRESSION_LAG_SECONDS` (read the box, never
the committed template or a systemd child fallback). Never a `sed` comment
swap or assignment-only rebuild:

```bash
set -euo pipefail
cd /home/nwm/NWM
set -a
. /home/nwm/NWM/infra/env/node27-timeseries-compression.env
set +a
: "${NODE27_TIMESERIES_COMPRESSION_LAG_SECONDS:?configured compression lag is required}"
uv run --no-sync python scripts/node27_issue1895_env_rewrite.py \
  --path /home/nwm/NWM/infra/env/node27-cold-residency.env \
  --stage g5 \
  --device-identity "$RUNNER_DEVICE_IDENTITY" \
  --lag-seconds "$NODE27_TIMESERIES_COMPRESSION_LAG_SECONDS"
test "$(stat -c '%a' infra/env/node27-cold-residency.env)" = "600"
set -a
. infra/env/node27-cold-residency.env
set +a
test "$NODE27_COLD_RESIDENCY_DEVICE_IDENTITY" = "$RUNNER_DEVICE_IDENTITY"
test "$NODE27_COLD_RESIDENCY_LAG_SECONDS" = "$NODE27_TIMESERIES_COMPRESSION_LAG_SECONDS"
```

Re-census before the first movement SQL — full binder (head/time/bracket/rc/E/S/
keys/digests), key-map comparison (never `zip` order), and machine `test = 0` for
cold-resident relations:

```bash
set -euo pipefail
cd /home/nwm/NWM
PRE_MOVEMENT_CENSUS="$RUN_ROOT/census/pre-movement-$RUN_STAMP.json"
export CENSUS_ARTIFACT="$PRE_MOVEMENT_CENSUS"
PRE_MOVEMENT_BRACKET="$RUN_ROOT/census/pre-movement-$RUN_STAMP.bracket"
export CENSUS_BRACKET="$PRE_MOVEMENT_BRACKET"
_start="$(/usr/bin/date -u +%FT%T.%N%:z)"
rc=0
uv run --no-sync python scripts/node27_cold_residency_census.py \
  --require-count "$REQUIRE_COUNT" \
  --output "$PRE_MOVEMENT_CENSUS" || rc=$?
_end="$(/usr/bin/date -u +%FT%T.%N%:z)"
printf '%s\n%s\n%s\n' "$_start" "$_end" "$rc" > "$PRE_MOVEMENT_BRACKET"
test "$rc" -eq 0 || { echo "NO-GO: pre-movement census exit $rc" >&2; exit 1; }
COLD_REL_COUNT="$(/usr/bin/docker exec nhms-db psql -U nhms -d nhms -tA -P pager=off -c \
  "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_tablespace t ON t.oid=c.reltablespace WHERE t.spcname='nhms_cold'")"
test "$COLD_REL_COUNT" = "0" || { echo "NO-GO: $COLD_REL_COUNT cold-resident relations before movement" >&2; exit 1; }
export ORIGINAL_CENSUS="$RUN_ROOT/census/pre-target-$RUN_STAMP.json"
uv run --no-sync python -m scripts.node27_issue1895_census_bind \
  --current "$PRE_MOVEMENT_CENSUS" \
  --original "$ORIGINAL_CENSUS" \
  --original-sha256 "$ORIGINAL_CENSUS_SHA256" \
  --digest "$CENSUS_DIGEST" \
  --bracket "$PRE_MOVEMENT_BRACKET" \
  --reviewed-sha "$REVIEWED_SHA"
```

Same original N ordered durable keys, same complete-source preimages, same inventory/parity and
capacity inputs, no unexplained extra eligible group, and zero cold-resident
relations — or movement stays at zero and the window is NO-GO.

**Rollback points after this moment are fixed.** Before this gate, an install
that failed or was interrupted while its private authority is live must be
handled by re-running the *exact same installer invocation* so shipping
`reconcile()` performs the rollback — no operator SQL, Docker, path, or catalog
action, and no rollback CLI (none exists), accepting only a terminal rollback
receipt. From the terminal `installed` receipt onward, including this
pre-movement census failing with zero groups moved, there is **no installer
rollback**: stop, preserve the installed topology (catalog/bind/path/device
referenced objects stay), keep writers/timers quiesced, and route the response to
the owning implementation issue. After the first group moves (G6) the same rule
applies, with no live move-back either.

### G6 — One group at a time

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: withdrawn G6 movement commands; do not execute

Preview first. The runner is dry-run by default, and the preview must show
**exactly one** selected group — the first remaining census key in ranked order —
with zero mutations. `selected_keys <=` is too weak: with `PER_TICK_BOUND=1` the
selection must be exactly one and equal to the census's first not-yet-cold key. A
`no_op` outcome or empty `selected` at this stage is NO-GO, because every census
key was all-source at G5. The runner's `--receipt-path` is the per-invocation
override; the env file value stays the lane default and is never edited for this.
The CLI is invoked **after** `set -a; .` of the cold env (or through the shipped
wrapper), never bare without that private env:

```bash
set -euo pipefail
cd /home/nwm/NWM
set -a
. /home/nwm/NWM/infra/env/node27-cold-residency.env
set +a
PREVIEW_RECEIPT="$RUN_ROOT/receipts/cold-dryrun-$RUN_STAMP.json"
PREVIEW_BRACKET="$RUN_ROOT/receipts/cold-dryrun-$RUN_STAMP.bracket"
export NODE27_COLD_RESIDENCY_RECEIPT_PATH="$PREVIEW_RECEIPT"
_start="$(/usr/bin/date -u +%FT%T.%N%:z)"
rc=0
uv run --no-sync python scripts/node27_cold_residency.py --receipt-path "$PREVIEW_RECEIPT" || rc=$?
_end="$(/usr/bin/date -u +%FT%T.%N%:z)"
printf '%s\n%s\n%s\n' "$_start" "$_end" "$rc" > "$PREVIEW_BRACKET"
test "$rc" -eq 0 || { echo "NO-GO: cold preview exit $rc" >&2; exit 1; }
/home/nwm/NWM/.venv/bin/python - "$PREVIEW_RECEIPT" "$ORIGINAL_CENSUS" "$PREVIEW_BRACKET" "$REVIEWED_SHA" "$ORIGINAL_CENSUS_SHA256" <<'PY'
import sys
from datetime import UTC, datetime
from pathlib import Path
from packages.common.node27_issue1895_private_receipt import read_held_private_json, read_held_private_text
receipt_path, census_path, bracket, head = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
_raw, receipt, _facts = read_held_private_json(Path(receipt_path), label="G6 preview receipt", stage="receipt")
from packages.common.node27_issue1895_census_bind import load_original_census
census, count = load_original_census(Path(census_path), expected_original_sha256=sys.argv[5], reviewed_sha=head)
bracket_text = read_held_private_text(Path(bracket), label="G6 preview bracket", stage="receipt")
lines = [line.strip() for line in bracket_text.splitlines() if line.strip()]
assert len(lines) == 3 and lines[2] == "0", lines
def _utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
assert receipt["schema_version"] == "1.1"
assert receipt["mode"] == "dry-run"
assert receipt["outcome"] == "clean", ("preview no_op/empty is NO-GO", receipt["outcome"])
assert receipt["per_tick_bound"] == 1
assert receipt["head_sha"] == head
assert _utc(lines[0]) <= _utc(receipt["generated_at"]) <= _utc(lines[1])
assert (datetime.now(UTC) - _utc(receipt["generated_at"])).total_seconds() <= 900
assert receipt["config_observed"] is True
assert receipt["target"]["observed"] is True
assert receipt["target"]["device_identity"] and receipt["target"]["container_exec_uid"]
assert receipt["inventory"]["observed"] is True
from packages.common.node27_issue1895_receipt import assert_sequential_tick_receipt, unique_migrated_observation, durable_key
planned = assert_sequential_tick_receipt(receipt, ordered_keys=census["group_keys"], expected_count=count, call_index=1, migrate_outcome="planned")
key = durable_key(planned["durable"])
assert key == census["group_keys"][0], (key, census["group_keys"][0])
assert planned["shell_sql_executed"] is False
print("preview OK:", key)
PY
```

Then, for **each** census key, exactly one `--enforce` invocation with a
**unique** receipt path — never a shared path, and never group N+1 before group
N's current-run receipt passes every gate. `PER_TICK_BOUND=1` means one tick
mutates at most one group; the rollout still issues one invocation per group
rather than trusting a tick to interleave. The loop reads keys with process
substitution and `while IFS= read -r GROUP` (never word-splitting through `for`
over a `$(...)` expansion), asserts the receipt's durable key equals `$GROUP`,
and checks the exact intent sidecar path `${RECEIPT%/*}/.${RECEIPT##*/}.intent`:

```bash
set -euo pipefail
cd /home/nwm/NWM
set -a
. /home/nwm/NWM/infra/env/node27-cold-residency.env
set +a
GROUP_INDEX=0
FILESYSTEM_LOG="$RUN_ROOT/receipts/filespace-$RUN_STAMP.txt"
: > "$FILESYSTEM_LOG"
chmod 600 "$FILESYSTEM_LOG"
while IFS= read -r GROUP; do
  GROUP_INDEX=$(( GROUP_INDEX + 1 ))
  STAMP="$(/usr/bin/date -u +%Y%m%dT%H%M%SZ)"
  RECEIPT="$RUN_ROOT/receipts/cold-enforce-$GROUP_INDEX-of-$REQUIRE_COUNT-$STAMP.json"
  BRACKET="$RECEIPT.bracket"
  export NODE27_COLD_RESIDENCY_RECEIPT_PATH="$RECEIPT"
  START_FREE="$(/usr/bin/df -B1 --output=avail /home /data/GHDC | /usr/bin/awk 'NR>1{printf "%s ", $1} END{print ""}')"
  _start="$(/usr/bin/date -u +%FT%T.%N%:z)"
  rc=0
  uv run --no-sync python scripts/node27_cold_residency.py --enforce \
    --receipt-path "$RECEIPT" || rc=$?
  _end="$(/usr/bin/date -u +%FT%T.%N%:z)"
  printf '%s\n%s\n%s\n' "$_start" "$_end" "$rc" > "$BRACKET"
  test "$rc" -eq 0 || { echo "NO-GO: group run exit $rc" >&2; exit 1; }
  stat -c '%a' "$RECEIPT" | /usr/bin/grep -qx 600
  INTENT="${RECEIPT%/*}/.${RECEIPT##*/}.intent"
  test ! -e "$INTENT" || { echo "NO-GO: intent sidecar still present: $INTENT" >&2; exit 1; }
  END_FREE="$(/usr/bin/df -B1 --output=avail /home /data/GHDC | /usr/bin/awk 'NR>1{printf "%s ", $1} END{print ""}')"
  HOT_BEFORE="$(printf '%s\n' $START_FREE | /usr/bin/awk 'NR==1{print}')"
  COLD_BEFORE="$(printf '%s\n' $START_FREE | /usr/bin/awk 'NR==2{print}')"
  HOT_AFTER="$(printf '%s\n' $END_FREE | /usr/bin/awk 'NR==1{print}')"
  COLD_AFTER="$(printf '%s\n' $END_FREE | /usr/bin/awk 'NR==2{print}')"
  uv run --no-sync python scripts/node27_issue1895_fs_reconcile.py \
    --receipt "$RECEIPT" \
    --hot-avail-before "$HOT_BEFORE" \
    --hot-avail-after "$HOT_AFTER" \
    --cold-avail-before "$COLD_BEFORE" \
    --cold-avail-after "$COLD_AFTER" \
    > "$RUN_ROOT/receipts/filespace-$GROUP_INDEX.json"
  chmod 600 "$RUN_ROOT/receipts/filespace-$GROUP_INDEX.json"
  printf 'group=%s before=%s after=%s\n' "$GROUP" "$START_FREE" "$END_FREE" >> "$FILESYSTEM_LOG"
  uv run --no-sync python -m scripts.node27_issue1895_sequential_receipt \
    --receipt "$RECEIPT" --census "$ORIGINAL_CENSUS" --call-index "$GROUP_INDEX" --migrate-outcome migrated \
    --original-sha256 "$ORIGINAL_CENSUS_SHA256" --reviewed-sha "$REVIEWED_SHA"
  /home/nwm/NWM/.venv/bin/python - "$RECEIPT" "$BRACKET" "$REVIEWED_SHA" "$ORIGINAL_CENSUS" "$GROUP" "$E" "$ORIGINAL_CENSUS_SHA256" <<'PY'
import sys
from datetime import UTC, datetime
from pathlib import Path
from packages.common.node27_issue1895_private_receipt import read_held_private_json, read_held_private_text
from packages.common.node27_issue1895_receipt import unique_migrated_observation, durable_key
path, bracket, head, census_path, expected_key, e_value = sys.argv[1:7]
bracket_text = read_held_private_text(Path(bracket), label="G6 receipt bracket", stage="receipt")
lines = [line.strip() for line in bracket_text.splitlines() if line.strip()]
assert len(lines) == 3 and lines[2] == "0", lines
def _utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
_raw, receipt, _facts = read_held_private_json(Path(path), label="G6 receipt", stage="receipt")
from packages.common.node27_issue1895_census_bind import load_original_census
census, count = load_original_census(Path(census_path), expected_original_sha256=sys.argv[7], reviewed_sha=head)
generated = _utc(receipt["generated_at"])
assert receipt["schema_version"] == "1.1"
assert receipt["mode"] == "enforce" and receipt["outcome"] == "clean"
assert receipt["state"] == "complete_target"
assert receipt["head_sha"] == head
assert _utc(lines[0]) <= generated <= _utc(lines[1]) and (datetime.now(UTC) - generated).total_seconds() <= 900
assert receipt["per_tick_bound"] == 1 and receipt["config_observed"] is True
observation = unique_migrated_observation(receipt)
assert observation["reconciliation"] == "complete_target"
assert observation["shell_sql_executed"] is True
assert observation["before"]["residency"] == "all_source"
assert observation["after"]["residency"] == "already_target"
assert {member["tablespace"] for member in observation["after"]["members"]} == {"nhms_cold"}
assert observation["before_parity"] == observation["after_parity"]
capacity = observation["capacity"]
assert capacity["approved"] is True, capacity["blockers"]
assert int(capacity["cold_reserve_bytes"]) == int(e_value) == int(capacity["wal_reserve_bytes"])
assert capacity["cold_free_bytes"] >= capacity["required_cold_bytes"]
assert capacity["hot_free_bytes"] >= capacity["required_hot_bytes"]
key = durable_key(observation["durable"])
assert key == expected_key, (key, expected_key)
matches = [group for group in census["groups"] if group["key"] == key]
assert len(matches) == 1, key
bound = matches[0]
assert observation["before"]["members"] == bound["members"], "census member preimage drifted"
assert observation["before_parity"] == bound["parity"], "census parity preimage drifted"
assert capacity["before_compression_total_bytes"] == bound["before_compression_total_bytes"]
assert capacity["retained_source_bytes"] == bound["retained_source_bytes"]
assert receipt["target"]["device_identity"] and receipt["target"]["container_exec_uid"]
print("group OK:", key)
PY
done < <(/home/nwm/NWM/.venv/bin/python -c 'import sys; from pathlib import Path; from packages.common.node27_issue1895_census_bind import load_original_census; census, count = load_original_census(Path(sys.argv[1]), expected_original_sha256=sys.argv[2], reviewed_sha=sys.argv[3]); print("\n".join(census["group_keys"]))' "$ORIGINAL_CENSUS" "$ORIGINAL_CENSUS_SHA256" "$REVIEWED_SHA")
test "$GROUP_INDEX" -eq "$REQUIRE_COUNT"
```

`df` output above is the **secondary** reconciliation input. The machine
owner `scripts/node27_issue1895_fs_reconcile.py` ties hot-space reclamation
and cold-space growth to the exact moved relation/index member bytes, with
filesystem allocation granularity and concurrent noise as the only allowed
tolerance. A reversed, missing, or out-of-budget delta is a trigger row
(stop, preserve, owning issue) even when both devices got bigger. The
**primary** proof remains each receipt's `capacity` fields (fresh cold/hot
free samples, required equations, member byte accounting).
A lingering intent sidecar next to a receipt means the tick is unfinished: do not
issue the next group; re-run the same invocation shape so startup fresh-reconciles
and terminally publishes the recovery receipt, and stop if that reconciliation
reports mixed or unknown. The intent sidecar lives at
`{receipt_dir}/.{receipt_name}.intent` (`intent_path_for` in
`packages/common/compressed_chunk_cold_receipt.py`); the check above spells the
shipping name exactly — never `$RECEIPT.with_name.intent` and never a guessed
path.

**The shipping runner has no move-back.**

**The shipping runner has no move-back.** `scripts/node27_cold_residency.py`
exposes no `--target`, no `--rollback`, and no inverse mode; the accepted
primitive's `pg_default` inverse exists only in the disposable #1892 oracle. Any
trigger after movement means: stop issuing later groups, no ad hoc SQL, no
production-only patch, keep every writer/timer/service quiesced, preserve the
catalog/bind/path/device topology, and route the response to the owning
implementation issue for a reviewed live move-back entrypoint.

### G7 — Verification while the timers stay stopped

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section, including old C1/C2/C3/performance wrappers
- retained_for: withdrawn G7 acceptance; use Retained PGDATA and display workloads above for surviving consumers

Recurring timers remain stopped throughout G7. First prove nothing active was
swept into cold storage — both counts machine-asserted as `0`:

```bash
set -euo pipefail
ACTIVE_IN_COLD="$(/usr/bin/docker exec nhms-db psql -U nhms -d nhms -tA -P pager=off -c \
  "SELECT count(*) FROM timescaledb_information.chunks ch JOIN pg_namespace n ON n.nspname=ch.chunk_schema JOIN pg_class c ON c.relnamespace=n.oid AND c.relname=ch.chunk_name JOIN pg_tablespace t ON t.oid=c.reltablespace WHERE t.spcname='nhms_cold' AND ch.is_compressed=false")"
test "$ACTIVE_IN_COLD" = "0" || { echo "NO-GO: $ACTIVE_IN_COLD active chunks in cold tablespace" >&2; exit 1; }
NOT_DEFAULT="$(/usr/bin/docker exec nhms-db psql -U nhms -d nhms -tA -P pager=off -c \
  "SELECT count(*) FROM timescaledb_information.chunks ch JOIN pg_namespace n ON n.nspname=ch.chunk_schema JOIN pg_class c ON c.relnamespace=n.oid AND c.relname=ch.chunk_name LEFT JOIN pg_tablespace t ON t.oid=c.reltablespace WHERE ch.is_compressed=false AND COALESCE(t.spcname,'pg_default') <> 'pg_default'")"
test "$NOT_DEFAULT" = "0" || { echo "NO-GO: $NOT_DEFAULT active chunks not in pg_default" >&2; exit 1; }
```

Then one bounded controlled ingest smoke, immediately re-quiesced. The autopipe
CLI's `--limit` (checked against `scripts/node27_autopipeline.py`) is the bounded
smoke; `--sources gfs,ifs` defaults are not changed:

```bash
set -euo pipefail
cd /home/nwm/NWM
set -a
. /home/nwm/NWM/infra/env/node27-ingest.env
set +a
SMOKE_LOG="$RUN_ROOT/receipts/ingest-smoke-$RUN_STAMP.log"
SMOKE_BRACKET="$RUN_ROOT/receipts/ingest-smoke-$RUN_STAMP.bracket"
_start="$(/usr/bin/date -u +%FT%T.%N%:z)"
rc=0
uv run --no-sync python scripts/node27_autopipeline.py --limit 1 > "$SMOKE_LOG" 2>&1 || rc=$?
_end="$(/usr/bin/date -u +%FT%T.%N%:z)"
printf '%s\n%s\n%s\n' "$_start" "$_end" "$rc" > "$SMOKE_BRACKET"
test "$rc" -eq 0 || { echo "NO-GO: controlled ingest smoke exit $rc" >&2; exit 1; }
systemctl --user stop nhms-node27-autopipe.service nhms-node27-autopipe.timer
/usr/bin/systemctl --user show nhms-node27-autopipe.service nhms-node27-autopipe.timer \
  -p ActiveState -p SubState -p Result > "$RUN_ROOT/receipts/autopipe-requiesced-$RUN_STAMP.txt"
/usr/bin/grep -c '^ActiveState=inactive$' "$RUN_ROOT/receipts/autopipe-requiesced-$RUN_STAMP.txt" | /usr/bin/grep -qx 2
FAILED_UNITS="$(/usr/bin/systemctl --user --failed --no-legend)"
test -z "$(printf '%s\n' "$FAILED_UNITS" | /usr/bin/grep -E 'nhms-node27')"
```

Then the node-27 oracle set, each with its own current-run output under
`$RUN_ROOT/receipts/`:

```bash
set -euo pipefail
cd /home/nwm/NWM
rc=0
uv run --no-sync pytest -q -m 'integration and timescaledb_210' \
  tests/test_compressed_chunk_cold_runtime_integration.py \
  > "$RUN_ROOT/receipts/realdb-cold-$RUN_STAMP.log" 2>&1 || rc=$?
test "$rc" -eq 0 || { echo "NO-GO: real-DB cold integration pytest exit $rc" >&2; exit 1; }
rc=0
uv run --no-sync pytest -q tests/test_node27_cold_residency_runtime_identity.py \
  tests/test_node27_cold_residency_publication.py tests/test_node27_cold_tablespace_cli.py \
  tests/test_node27_cold_residency_census.py > "$RUN_ROOT/receipts/realdb-lanes-$RUN_STAMP.log" 2>&1 || rc=$?
test "$rc" -eq 0 || { echo "NO-GO: real-DB lane pytest exit $rc" >&2; exit 1; }
```

C1: start the display API with the repository wrapper.  The wrapper alone sources
`infra/env/display.env`; the C1 observer independently reads only the port assignment
without sourcing or exporting the file, never puts a DSN in argv or a receipt, resolves
the exact systemd MainPID and both cgroup bindings, and proves the full readonly runtime
configuration plus the exact Slurm 404.  The start log is not evidence; only the unique
private exact-SHA receipt and PASS-only binder are C1 evidence. It uses the fixed
local `http://127.0.0.1:` plus the parsed canonical port origin and the
`nhms-display-api.service` systemd MainPID/cgroup; never `pgrep -f`. The owner publishes
an euid-owned private mode-0600 nlink-1 receipt
beneath the prechecked mode-0700 `$RUN_ROOT/receipts` parent.

```bash
set -euo pipefail
cd /home/nwm/NWM
C1_RECEIPT="$RUN_ROOT/receipts/c1-display-runtime-$RUN_STAMP.json"
test ! -e "$C1_RECEIPT"
C1_CMD_START="$(/usr/bin/date -u +%FT%T.%N%:z)"
rc=0
scripts/ops/start-display-api.sh | /usr/bin/tee "$RUN_ROOT/receipts/display-start-$RUN_STAMP.log" || rc=$?
test "$rc" -eq 0 || { echo "NO-GO: display start wrapper exit $rc" >&2; exit 1; }
rc=0
uv run --no-sync python scripts/node27_issue1895_display_runtime.py \
  --display-env /home/nwm/NWM/infra/env/display.env \
  --receipt-path "$C1_RECEIPT" \
  --head-sha "$REVIEWED_SHA" --reviewed-sha "$REVIEWED_SHA" || rc=$?
C1_CMD_END="$(/usr/bin/date -u +%FT%T.%N%:z)"
test "$rc" -eq 0 || { echo "NO-GO: C1 display runtime owner exit $rc" >&2; exit 1; }
uv run --no-sync check-jsonschema --schemafile schemas/node27_issue1895_c1_display_runtime_receipt.schema.json "$C1_RECEIPT"
C1_PORT="$(uv run --no-sync python -c 'from pathlib import Path; from packages.common.node27_issue1895_display_runtime import read_display_port; print(read_display_port(Path("/home/nwm/NWM/infra/env/display.env"))[0])')"
uv run --no-sync python scripts/node27_issue1895_display_runtime_bind.py \
  --receipt "$C1_RECEIPT" --reviewed-sha "$REVIEWED_SHA" --port "$C1_PORT" \
  --cmd-start "$C1_CMD_START" --cmd-end "$C1_CMD_END"
```

C2 (denied-write matrix) is the canonical existing validator, not a second
simulated matrix.  It receives a private DSN only in its short command scope.
The evidence root is a unique child of the validator's already approved repository
`artifacts/` root; `RUN_ROOT/receipts` is deliberately not used.  Both ambient DSN
keys are unset before bind, then removed even if validation fails.  A canonical
PASS summary plus all three authoritative siblings is accepted into a separate
exact-SHA C2 receipt; log text never decides PASS/BLOCKED.

```bash
set -euo pipefail
cd /home/nwm/NWM
unset NHMS_DISPLAY_READONLY_DATABASE_URL NHMS_READONLY_DB_VALIDATION_DATABASE_URL
RC_DSN_FILE="$RUN_ROOT/env/readonly-dsn-$RUN_STAMP.env"
test ! -e "$RC_DSN_FILE"
test "$(stat -c '%u' "$(dirname "$RC_DSN_FILE")")" = "$(id -u)"
test "$(stat -c '%a' "$(dirname "$RC_DSN_FILE")")" = "700"
uv run --no-sync python scripts/node27_issue1895_bind_readonly_dsn.py \
  --display-env /home/nwm/NWM/infra/env/display.env --rc-dsn-file "$RC_DSN_FILE"
test "$(stat -c '%u' "$RC_DSN_FILE")" = "$(id -u)"
test "$(stat -c '%a' "$RC_DSN_FILE")" = "600"
test "$(stat -c '%h' "$RC_DSN_FILE")" = "1"
RC_EVIDENCE_ROOT="$(mktemp -d "$REPO_ROOT/artifacts/.nhms-issue1895-readonly-XXXXXX")"
chmod 0700 "$RC_EVIDENCE_ROOT"
test "$(stat -c '%u' "$RC_EVIDENCE_ROOT")" = "$(id -u)"
test "$(stat -c '%a' "$RC_EVIDENCE_ROOT")" = "700"
RC_RUN_ID="issue1895-readonly-$RUN_STAMP"
RC_GFS_RUN_ID="$RC_RUN_ID-gfs"
RC_IFS_RUN_ID="$RC_RUN_ID-ifs"
C2_RECEIPT="$RUN_ROOT/receipts/c2-readonly-boundary-$RUN_STAMP.json"
test ! -e "$C2_RECEIPT"
C2_CMD_START="$(/usr/bin/date -u +%FT%T.%N%:z)"
set +e
(
  set -a; . "$RC_DSN_FILE"; set +a
  for SOURCE in GFS IFS; do
    case "$SOURCE" in
      GFS) SOURCE_RUN_ID="$RC_GFS_RUN_ID" ;;
      IFS) SOURCE_RUN_ID="$RC_IFS_RUN_ID" ;;
      *) echo "NO-GO: closed C2 source set drifted" >&2; exit 1 ;;
    esac
    NHMS_READONLY_DB_VALIDATION_SOURCE="$SOURCE" \
      NHMS_READONLY_DB_VALIDATION_EVIDENCE_RUN_ID="$SOURCE_RUN_ID" \
      uv run --no-sync python scripts/validate_readonly_db_boundary.py \
        --evidence-root "$RC_EVIDENCE_ROOT" --run-id "$SOURCE_RUN_ID" || exit $?
  done
  uv run --no-sync python scripts/validate_readonly_db_boundary.py \
    --evidence-root "$RC_EVIDENCE_ROOT" --run-id "$RC_RUN_ID" \
    --merge-source-dir "$RC_EVIDENCE_ROOT/$RC_GFS_RUN_ID/db/readonly-db-boundary" \
    --merge-source-dir "$RC_EVIDENCE_ROOT/$RC_IFS_RUN_ID/db/readonly-db-boundary" \
    --merge-declared-source GFS --merge-declared-source IFS
)
RC_VALIDATOR_EXIT=$?
unset NHMS_DISPLAY_READONLY_DATABASE_URL NHMS_READONLY_DB_VALIDATION_DATABASE_URL
set -e
test "$RC_VALIDATOR_EXIT" -eq 0 || { echo "NO-GO: canonical readonly validator exit $RC_VALIDATOR_EXIT" >&2; exit 1; }
uv run --no-sync python scripts/node27_issue1895_readonly_accept.py \
  --evidence-root "$RC_EVIDENCE_ROOT" --run-id "$RC_RUN_ID" --receipt-path "$C2_RECEIPT" \
  --head-sha "$REVIEWED_SHA" --reviewed-sha "$REVIEWED_SHA"
C2_CMD_END="$(/usr/bin/date -u +%FT%T.%N%:z)"
uv run --no-sync check-jsonschema --schemafile schemas/node27_issue1895_c2_readonly_boundary_receipt.schema.json "$C2_RECEIPT"
uv run --no-sync python scripts/node27_issue1895_readonly_accept_bind.py \
  --receipt "$C2_RECEIPT" --evidence-root "$RC_EVIDENCE_ROOT" --run-id "$RC_RUN_ID" \
  --reviewed-sha "$REVIEWED_SHA" --cmd-start "$C2_CMD_START" --cmd-end "$C2_CMD_END"
```

C3 is a direct, machine-bound current publication/display receipt for this #1895
invocation.  (The generic multi-lane aggregator that once stood beside it was
deleted in #3221 and is not part of G7.)  C4
(browser e2e on `/` and `/ops`) still runs first and remains its own dedicated
receipt lane.  The direct C3 owner then binds its PASS receipt to C4's exact bytes,
C4's strict GFS/IFS job-log facts, current loopback API identities, readonly DB
rows, source-scoped registry completeness, and the G1 valid-times baseline.  This
proves the current published display chain without claiming scheduling by the compute role.
This rollout waives nothing in C1-C4.  The dedicated
C4 display receipt lane and independent #1970 river-click P95 lane are executable fences below. The legacy
monitoring lane was retired by #3202 and was never a C4 substitute. C4 invokes the five-key lane with the
current frontend/API origins and current C4 basin/segment pins, then accepts
only its current-run PASS receipt through schema and PASS-only binder. Draft
2020-12 schema validation covers the representable receipt structure and
formats; the PASS-only semantic validator and binder additionally enforce the
cross-field requirement that the GFS and IFS `ops.*.job_id` values differ. It
never sets `VITE_AUTH_ROLE` or `VITE_ENABLE_ROLE_OVERRIDE`. Mocked regression is
explicitly NOT a live receipt; missing URLs make a lane BLOCKED, never PASS.
Plan and latency gates, one cold and one hot window:

```bash
set -euo pipefail
cd /home/nwm/NWM
FRONTEND_ORIGIN="${PLAYWRIGHT_LIVE_BASE_URL:?current frontend origin is required}"
API_ORIGIN="${PLAYWRIGHT_LIVE_API_BASE_URL:?current API origin is required}"
C4_DIR=$(mktemp -d "$RUN_ROOT/receipts/c4-display-XXXXXX")
chmod 0700 "$C4_DIR"
test "$(stat -c '%u' "$C4_DIR")" = "$(id -u)"
test "$(stat -c '%a' "$C4_DIR")" = "700"
C4_RECEIPT="$C4_DIR/nhms-frontend-c4-live-evidence-$(/usr/bin/date -u +%Y%m%dT%H%M%SZ).json"
C4_CMD_START=$(/usr/bin/date -u +%s)
test ! -e "$C4_RECEIPT"
cd "$REPO_ROOT" || { echo "BLOCKED: REPO_ROOT unreachable"; exit 1; }
set +e
PLAYWRIGHT_LIVE_BASE_URL="$FRONTEND_ORIGIN" \
PLAYWRIGHT_LIVE_API_BASE_URL="$API_ORIGIN" \
PLAYWRIGHT_LIVE_C4_BASIN_ID="${PLAYWRIGHT_LIVE_C4_BASIN_ID:?current C4 basin pin is required}" \
PLAYWRIGHT_LIVE_C4_SEGMENT_ID="${PLAYWRIGHT_LIVE_C4_SEGMENT_ID:?current C4 segment pin is required}" \
PLAYWRIGHT_LIVE_C4_RECEIPT_PATH="$C4_RECEIPT" \
corepack pnpm@10.11.0 --dir "$REPO_ROOT/apps/frontend" run test:e2e:live-c4-display
C4_CMD_EXIT=$?; set -e
C4_CMD_END=$(/usr/bin/date -u +%s)
test "$C4_CMD_EXIT" = "0"
test -f "$C4_RECEIPT" && test ! -L "$C4_RECEIPT"
test "$(stat -c '%u' "$C4_RECEIPT")" = "$(id -u)"
test "$(stat -c '%a' "$(dirname "$C4_RECEIPT")")" = "700"
test "$(stat -c '%u' "$(dirname "$C4_RECEIPT")")" = "$(id -u)"
test "$C4_CMD_START" -le "$(stat -c '%Y' "$C4_RECEIPT")"
test "$(stat -c '%Y' "$C4_RECEIPT")" -le "$C4_CMD_END"
test "$(stat -c '%s' "$C4_RECEIPT")" -gt 0
test "$(stat -c '%s' "$C4_RECEIPT")" -le 262144
test "$(stat -c '%a' "$C4_RECEIPT")" = "600"
test "$(stat -c '%h' "$C4_RECEIPT")" = "1"
uv run --no-sync check-jsonschema --schemafile schemas/frontend_c4_live_evidence.schema.json "$C4_RECEIPT"
node "$REPO_ROOT/apps/frontend/scripts/c4-receipt-binder.mjs" \
  --receipt "$C4_RECEIPT" \
  --frontend-origin "$FRONTEND_ORIGIN" \
  --api-origin "$API_ORIGIN" \
  --basin-id "$PLAYWRIGHT_LIVE_C4_BASIN_ID" \
  --segment-id "$PLAYWRIGHT_LIVE_C4_SEGMENT_ID" \
  --cmd-start "$C4_CMD_START" --cmd-end "$C4_CMD_END"
RIVER_DIR=$(mktemp -d "$RUN_ROOT/receipts/river-click-XXXXXX")
chmod 0700 "$RIVER_DIR"
test "$(stat -c '%u' "$RIVER_DIR")" = "$(id -u)"
test "$(stat -c '%a' "$RIVER_DIR")" = "700"
RECEIPT="$RIVER_DIR/nhms-frontend-river-click-live-evidence-$(/usr/bin/date -u +%Y%m%dT%H%M%SZ).json"
CMD_START=$(/usr/bin/date -u +%s)
test ! -e "$RECEIPT"
cd "$REPO_ROOT" || { echo "BLOCKED: REPO_ROOT unreachable"; exit 1; }
set +e
PLAYWRIGHT_LIVE_BASE_URL="$FRONTEND_ORIGIN" \
PLAYWRIGHT_LIVE_API_BASE_URL="$API_ORIGIN" \
PLAYWRIGHT_LIVE_RIVER_BASIN_ID="${PLAYWRIGHT_LIVE_RIVER_BASIN_ID-}" \
PLAYWRIGHT_LIVE_RIVER_SEGMENT_ID="${PLAYWRIGHT_LIVE_RIVER_SEGMENT_ID-}" \
PLAYWRIGHT_LIVE_RIVER_CLICK_RECEIPT_PATH="$RECEIPT" \
corepack pnpm@10.11.0 --dir "$REPO_ROOT/apps/frontend" run test:e2e:live-river-click
CMD_EXIT=$?; set -e
CMD_END=$(/usr/bin/date -u +%s)
test "$CMD_EXIT" = "0"
test -f "$RECEIPT" && test ! -L "$RECEIPT"
test "$(stat -c '%u' "$RECEIPT")" = "$(id -u)"
test "$(stat -c '%a' "$(dirname "$RECEIPT")")" = "700"
test "$(stat -c '%u' "$(dirname "$RECEIPT")")" = "$(id -u)"
test "$CMD_START" -le "$(stat -c '%Y' "$RECEIPT")"
test "$(stat -c '%Y' "$RECEIPT")" -le "$CMD_END"
test "$(stat -c '%s' "$RECEIPT")" -gt 0
test "$(stat -c '%s' "$RECEIPT")" -le 262144
test "$(stat -c '%a' "$RECEIPT")" = "600"
test "$(stat -c '%h' "$RECEIPT")" = "1"
uv run --no-sync check-jsonschema --schemafile schemas/frontend_river_click_live_evidence.schema.json "$RECEIPT"
node "$REPO_ROOT/apps/frontend/scripts/river-click-receipt-binder.mjs" \
  --receipt "$RECEIPT" \
  --frontend-origin "$PLAYWRIGHT_LIVE_BASE_URL" \
  --api-origin "$PLAYWRIGHT_LIVE_API_BASE_URL" \
  --basin-id "$PLAYWRIGHT_LIVE_RIVER_BASIN_ID" \
  --segment-id "$PLAYWRIGHT_LIVE_RIVER_SEGMENT_ID" \
  --cmd-start "$CMD_START" --cmd-end "$CMD_END"
```

The #1342 SQL/API oracle is the checked-in owner. It measures the shipping
M11 `forecast_series()` explicit-cycle path for four product lanes
(GFS-hot, IFS-hot, GFS-cold, IFS-cold). Seq Scan on the relevant fact
path remains banned. Normal `DecompressChunk` of the query's own
compressed candidate is allowed. Shared Hit+Read is the root Plan
query-level total — never grepping `Shared Read Buffers:` text and never
summing parent plus child counters. The browser gate is the merged #1970
1+20 lane and is strict `p95_ms < 2000` via its PASS-only binder.

```bash
set -euo pipefail
cd /home/nwm/NWM
PERF_RECEIPT="$RUN_ROOT/receipts/performance-$RUN_STAMP.json"
PERF_COMMIT="$PERF_RECEIPT.commit"
PERF_BRACKET="$RUN_ROOT/receipts/performance-$RUN_STAMP.bracket"
test ! -e "$PERF_RECEIPT"
test ! -e "$PERF_COMMIT"
test ! -e "$PERF_BRACKET"
test "$(stat -c '%a' "$(dirname "$PERF_RECEIPT")")" = "700"
BASIN_ID="${PLAYWRIGHT_LIVE_RIVER_BASIN_ID:?river basin pin is required}"
SEGMENT_ID="${PLAYWRIGHT_LIVE_RIVER_SEGMENT_ID:?river segment pin is required}"
_start="$(/usr/bin/date -u +%FT%T.%N%:z)"
rc=0
(
  set -a; . "$RC_DSN_FILE"; set +a
  uv run --no-sync python scripts/node27_issue1895_performance_oracle.py \
    --display-env /home/nwm/NWM/infra/env/display.env \
    --receipt-path "$PERF_RECEIPT" \
    --basin-id "$BASIN_ID" \
    --segment-id "$SEGMENT_ID" \
    --head-sha "$REVIEWED_SHA" \
    --reviewed-sha "$REVIEWED_SHA"
) || rc=$?
unset NHMS_DISPLAY_READONLY_DATABASE_URL NHMS_READONLY_DB_VALIDATION_DATABASE_URL
_end="$(/usr/bin/date -u +%FT%T.%N%:z)"
printf '%s\n%s\n%s\n' "$_start" "$_end" "$rc" > "$PERF_BRACKET"
test "$rc" -eq 0 || { echo "NO-GO: performance oracle exit $rc" >&2; exit 1; }
test -f "$PERF_RECEIPT" && test ! -L "$PERF_RECEIPT"
test -f "$PERF_COMMIT" && test ! -L "$PERF_COMMIT"
test "$(stat -c '%u' "$PERF_RECEIPT")" = "$(id -u)"
test "$(stat -c '%a' "$PERF_RECEIPT")" = "600"
test "$(stat -c '%h' "$PERF_RECEIPT")" = "1"
test "$(stat -c '%u' "$PERF_COMMIT")" = "$(id -u)"
test "$(stat -c '%a' "$PERF_COMMIT")" = "600"
test "$(stat -c '%h' "$PERF_COMMIT")" = "1"
uv run --no-sync python scripts/node27_issue1895_performance_bind.py \
  --receipt "$PERF_RECEIPT" \
  --commit "$PERF_COMMIT" \
  --reviewed-sha "$REVIEWED_SHA" \
  --basin-id "$BASIN_ID" \
  --segment-id "$SEGMENT_ID" \
  --bracket "$PERF_BRACKET"
```

Normal `DecompressChunk` of the query's own compressed candidate is
allowed. The invalid all-chunk decompression fail is deleted. Seq Scan
on the relevant fact path, out-of-window chunks, empty curves, filter
ratio > 10, shared buffers > 5000, missing segment-bound access, and
unrelated decompressed/touched chunks remain closed failures. The G7
binder accepts only a current-run receipt plus exclusive commit marker.

The #1342 performance owner above has completed before C3. C3 then performs the
only current identity-only API, parameterized readonly SQL, registry complete-cycle
and valid-times reads for this G7. It never reads series bodies or headers, never
uses Docker superuser `psql`, and rejects partial, mixed, or historical cycles.
`valid-times-baseline.json` is the G1-captured pre-mutation response under
`$RUN_ROOT/census/` (never `$RUN_ROOT/receipts/`, which does not exist for it).

C3 runs only after the C4 and performance PASS binders above. Restore the private
C2 DSN only for this one readonly owner command, then immediately unset it; it is
never exported to browser or later commands. The owner and binder use only the
checked-in node-27 scheduler registry authority
`/home/ghdc/nwm/object-store/scheduler/registry/manifest-last.json`; neither CLI
accepts an override, symlink, or private mirror. Its schema, self-checksum,
calendar-valid `generated_at`, descriptor facts, and bytes are bound into C3 and
re-read by the binder; registry mtime is not a freshness oracle.
`PLAYWRIGHT_LIVE_C4_BASIN_ID` is the C3 basin pin, so C3 cannot derive its expected
set from rows it is validating.

```bash
set -euo pipefail
cd "$REPO_ROOT"
C3_RECEIPT="$RUN_ROOT/receipts/c3-current-publication-display-$RUN_STAMP.json"
test ! -e "$C3_RECEIPT"
C3_CMD_START="$(/usr/bin/date -u +%FT%T.%N%:z)"
rc=0
(
  set -a; . "$RC_DSN_FILE"; set +a
  uv run --no-sync python scripts/node27_issue1895_publication_current.py \
    --display-env /home/nwm/NWM/infra/env/display.env \
    --basin-id "$PLAYWRIGHT_LIVE_C4_BASIN_ID" \
    --baseline-valid-times "$RUN_ROOT/census/valid-times-baseline.json" \
    --c4-receipt "$C4_RECEIPT" --receipt-path "$C3_RECEIPT" \
    --head-sha "$REVIEWED_SHA" --reviewed-sha "$REVIEWED_SHA"
) || rc=$?
unset NHMS_DISPLAY_READONLY_DATABASE_URL NHMS_READONLY_DB_VALIDATION_DATABASE_URL
C3_CMD_END="$(/usr/bin/date -u +%FT%T.%N%:z)"
test "$rc" -eq 0 || { echo "NO-GO: C3 current publication owner exit $rc" >&2; exit 1; }
uv run --no-sync check-jsonschema --schemafile schemas/node27_issue1895_c3_current_publication_display_receipt.schema.json "$C3_RECEIPT"
uv run --no-sync python scripts/node27_issue1895_publication_current_bind.py \
  --receipt "$C3_RECEIPT" --reviewed-sha "$REVIEWED_SHA" \
  --basin-id "$PLAYWRIGHT_LIVE_C4_BASIN_ID" --c4-receipt "$C4_RECEIPT" \
  --cmd-start "$C3_CMD_START" --cmd-end "$C3_CMD_END"
```

Any G7 failure is a trigger row: stop, keep everything quiesced, preserve
topology. The river-click `p95_ms < 2000` gate is the merged #1970 lane and
its PASS-only binder above; it is not faked by a curl/plan proxy and is not
satisfied by the legacy monitoring lane, which was retired by #3202.

### G8 — Preliminary GO, natural tick, evidence, closure

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: withdrawn G8 timer/closure/archive procedure; no activation, closing or archive execution authorized

Restoring timer enablement requires a **written** preliminary GO recorded in this
issue's thread by the issuing authority — a chat ack, a green local run, or the
operator's own judgement is not it. Then restore exactly what G4 recorded, in the
same order it was taken. **Never use `enable --now` to force a tick**: the natural
tick must be produced by the timer's own `OnCalendar`, not by the operator.

```bash
set -euo pipefail
cd /home/nwm/NWM
test -f "$UNITS_ENABLE_STATE" || { echo "NO-GO: UNITS_ENABLE_STATE missing (G4 never created it)" >&2; exit 1; }
set -a
. /home/nwm/NWM/infra/env/node27-cold-residency.env
set +a
: "${NODE27_COLD_RESIDENCY_LAG_SECONDS:?cold lag is required}"
PRE_NATURAL="$RUN_ROOT/census/pre-natural-$RUN_STAMP.json"
W8_PATH="$RUN_ROOT/census/w8-$RUN_STAMP.json"
test ! -e "$PRE_NATURAL"
# PRE_NATURAL proves durable catalog sets before timer restoration. It is not a
# receipt horizon and never supplies the receipt's expected watermark/cutoff.
uv run --no-sync python -m scripts.node27_issue1895_post_target_observe \
  --baseline "$ORIGINAL_CENSUS" --output "$PRE_NATURAL" --reviewed-sha "$REVIEWED_SHA" \
  --original-sha256 "$ORIGINAL_CENSUS_SHA256" \
  --lag-seconds "$NODE27_COLD_RESIDENCY_LAG_SECONDS" --display-env /home/nwm/NWM/infra/env/display.env
chmod 600 "$PRE_NATURAL"
TIMER_BEFORE="$(/usr/bin/systemctl --user show nhms-node27-timeseries-compression.timer -p LastTriggerUSec --value)"
SERVICE_BEFORE="$(/usr/bin/systemctl --user show nhms-node27-timeseries-compression.service -p ExecMainStartTimestamp --value)"
while read -r UNIT STATE; do
  case "$STATE" in
    enabled)
      /usr/bin/systemctl --user enable "$UNIT"
      case "$UNIT" in
        *.timer) /usr/bin/systemctl --user start "$UNIT" ;;  # re-arm the stopped timer in this session; start on a timer never runs the oneshot
        *) echo "NO-GO: enabled $UNIT is not a timer; starting a service would fabricate a tick" >&2; exit 1 ;;
      esac ;;
    static) : ;;                                       # static service: no [Install], cannot be enabled — never enable --now, never start
    masked|unknown) echo "NO-GO: unexpected enablement state $STATE for $UNIT" >&2; exit 1 ;;
    disabled) : ;;                                     # stays disabled; record only
    *) echo "NO-GO: unexpected enablement state $STATE for $UNIT" >&2; exit 1 ;;
  esac
done < "$UNITS_ENABLE_STATE"
/usr/bin/systemctl --user is-enabled nhms-node27-timeseries-compression.timer | /usr/bin/grep -qx enabled
/usr/bin/systemctl --user is-active nhms-node27-timeseries-compression.timer | /usr/bin/grep -qx active
```

The timer/service baseline (`LastTriggerUSec` / `ExecMainStartTimestamp`) is
captured **before** re-enabling or starting any timer so a `Persistent=true`
catch-up can be observed as the natural tick. Comparing post-state to that
baseline after `systemctl start` is the only legal order.

The loop restores **only** the G4-recorded `UnitFileState`. An `enabled` unit is
always a `.timer` here (every recorded service is `static`, with no `[Install]`
section) and needs **both** `enable` (persist the symlink) and `start` (re-arm it
in this live session — G4 `stop`ped the timer, and `enable` alone leaves a
stopped timer stopped until the user manager restarts, so the natural tick could
never fire). `start` on a *timer* arms it without executing the oneshot; the tick
still comes from the timer's own `OnCalendar` (or systemd's persisted catch-up
for the missed 04:25 slot, allowed because `Persistent=true`). The nested
`*.timer)` guard is fail-closed: an enabled non-timer unit is NO-GO rather than
an operator-started service. `enable --now` and `start` on a *oneshot service*
remain banned — both would fabricate a tick the operator forced. `static` service
stays **unregistered** (it cannot be enabled; starting it would fabricate a
tick), `disabled` stays disabled, and `masked`/`unknown` is NO-GO. The
post-restore `is-enabled/is-active` checks prove the timer is armed and will fire
on its own; no oneshot service was started by the operator.

Observe at least one natural serialized tick of the 04:25 UTC compression oneshot
(compression first, cold residency as its second sequential `ExecStart`) and
require either a newly terminal group's automatic convergence or a
catalog-proven truthful no-op. Evidence is `LastTriggerUSec` (timer) +
`ExecMainStartTimestamp`/`ExecMainExitTimestamp` (service) — **not** `sleep 1`
or `inotifywait`; the poll sleep only waits, the fields are the proof:

```bash
set -euo pipefail
cd /home/nwm/NWM
NATURAL_RECEIPT=/home/nwm/NWM/artifacts/receipts/node27_timeseries_cold_residency.json
: "${TIMER_BEFORE:?timer baseline must be captured before systemctl start}"
: "${SERVICE_BEFORE:?service baseline must be captured before systemctl start}"
_waited=0
while [ "$_waited" -lt 9000 ]; do
  /usr/bin/sleep 5
  _waited=$(( _waited + 5 ))
  TIMER_AFTER="$(/usr/bin/systemctl --user show nhms-node27-timeseries-compression.timer -p LastTriggerUSec --value)"
  SERVICE_NOW="$(/usr/bin/systemctl --user show nhms-node27-timeseries-compression.service -p ExecMainStartTimestamp --value)"
  if [ "$TIMER_AFTER" != "$TIMER_BEFORE" ] && [ "$SERVICE_NOW" != "$SERVICE_BEFORE" ]; then
    break
  fi
done
test "$TIMER_AFTER" != "$TIMER_BEFORE" || { echo "NO-GO: timer never fired" >&2; exit 1; }
test "$SERVICE_NOW" != "$SERVICE_BEFORE" || { echo "NO-GO: service never started" >&2; exit 1; }
SERVICE_START="$SERVICE_NOW"
_waited=0
RESULT=""
while [ "$_waited" -lt 9000 ]; do
  /usr/bin/sleep 5
  _waited=$(( _waited + 5 ))
  SERVICE_RESULT="$(/usr/bin/systemctl --user show nhms-node27-timeseries-compression.service -p Result --value)"
  SERVICE_ACTIVE="$(/usr/bin/systemctl --user show nhms-node27-timeseries-compression.service -p ActiveState --value)"
  if [ "$SERVICE_ACTIVE" = "inactive" ]; then
    RESULT="$SERVICE_RESULT"
    break
  fi
done
test -n "$RESULT" || { echo "NO-GO: service did not reach a terminal state" >&2; exit 1; }
test "$RESULT" = "success" || { echo "NO-GO: service Result=$RESULT" >&2; exit 1; }
SERVICE_EXIT="$(/usr/bin/systemctl --user show nhms-node27-timeseries-compression.service -p ExecMainExitTimestamp --value)"
test -n "$SERVICE_EXIT" || { echo "NO-GO: service exit timestamp is missing" >&2; exit 1; }
stat -c '%a' "$NATURAL_RECEIPT" | /usr/bin/grep -qx 600
FAILED_UNITS="$(/usr/bin/systemctl --user --failed --no-legend)"
test -z "$(printf '%s\n' "$FAILED_UNITS" | /usr/bin/grep -E 'nhms-node27')" || {
  echo "NO-GO: issue-owned failed unit" >&2; exit 1; }
TIMER_SHOW="$RUN_ROOT/receipts/timer-show-$RUN_STAMP.txt"
SERVICE_SHOW="$RUN_ROOT/receipts/service-show-$RUN_STAMP.txt"
SYSTEMD_FACTS="$RUN_ROOT/receipts/systemd-facts-$RUN_STAMP.json"
test ! -e "$TIMER_SHOW"
test ! -e "$SERVICE_SHOW"
test ! -e "$RUN_ROOT/receipts/systemd-facts-$RUN_STAMP.json"
/usr/bin/systemctl --user show nhms-node27-timeseries-compression.timer \
  -p Id -p Unit -p FragmentPath > "$TIMER_SHOW"
/usr/bin/systemctl --user show nhms-node27-timeseries-compression.service \
  -p Id -p FragmentPath -p ExecStart -p InvocationID -p ExecMainStartTimestamp -p ExecMainExitTimestamp -p Result \
  > "$SERVICE_SHOW"
chmod 600 "$TIMER_SHOW" "$SERVICE_SHOW"
uv run --no-sync python scripts/node27_issue1895_systemd_facts.py \
  --timer-show "$TIMER_SHOW" --service-show "$SERVICE_SHOW" --output "$SYSTEMD_FACTS"
test -f "$SYSTEMD_FACTS" && test ! -L "$SYSTEMD_FACTS"
test "$(stat -c '%u' "$SYSTEMD_FACTS")" = "$(id -u)"
test "$(stat -c '%a' "$SYSTEMD_FACTS")" = "600"
test "$(stat -c '%h' "$SYSTEMD_FACTS")" = "1"
# W8/C8 is the post-tick external independent horizon: after G7 and the natural
# service's LastTrigger/ExecMainStart/Result=success/ExecMainExit proof, never G1
# and never receipt self-report. An advance in the narrow post-tick observation
# window fails exact comparison rather than widening the horizon.
test ! -e "$W8_PATH"
uv run --no-sync python scripts/node27_issue1895_watermark.py \
  --output "$W8_PATH" --lag-seconds "$NODE27_COLD_RESIDENCY_LAG_SECONDS" \
  --display-env /home/nwm/NWM/infra/env/display.env
test -f "$W8_PATH" && test ! -L "$W8_PATH"
test "$(stat -c '%u' "$W8_PATH")" = "$(id -u)"
test "$(stat -c '%a' "$W8_PATH")" = "600"
test "$(stat -c '%h' "$W8_PATH")" = "1"
NATURAL_RECEIPT="$NATURAL_RECEIPT" \
  TIMER_AFTER="$TIMER_AFTER" SERVICE_START="$SERVICE_START" SERVICE_EXIT="$SERVICE_EXIT" \
  REVIEWED_SHA="$REVIEWED_SHA" W8_PATH="$W8_PATH" \
  /home/nwm/NWM/.venv/bin/python <<'PY'
import os
from datetime import UTC, datetime
from pathlib import Path
from packages.common.node27_issue1895_private_receipt import read_held_private_json
from packages.common.node27_issue1895_timer import assert_natural_receipt_identity
from packages.common.node27_issue1895_watermark import assert_independent_receipt_horizon
_raw, receipt, _facts = read_held_private_json(Path(os.environ["NATURAL_RECEIPT"]), label="G8 natural receipt", stage="timer", require_private_parent=False)
_hraw, horizon, _hfacts = read_held_private_json(Path(os.environ["W8_PATH"]), label="G8 watermark", stage="timer")
def _utc(value):
    value = value.strip()
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        parsed = datetime.strptime(value, "%a %Y-%m-%d %H:%M:%S %Z")
    return parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
assert receipt["mode"] == "enforce" and receipt["outcome"] in {"clean", "no_op"}
assert receipt["schema_version"] == "1.1" and receipt["config_observed"] is True
assert receipt["head_sha"] == os.environ["REVIEWED_SHA"]
assert (datetime.now(UTC) - _utc(receipt["generated_at"])).total_seconds() <= 900
assert _utc(os.environ["SERVICE_START"]) <= _utc(receipt["generated_at"]) <= _utc(os.environ["SERVICE_EXIT"])
assert_natural_receipt_identity(
    receipt,
    reviewed_sha=os.environ["REVIEWED_SHA"],
    expected_cutoff=horizon["cutoff"],
    expected_watermark=horizon["watermark"],
    invoked_unit="nhms-node27-timeseries-compression.service",
)
assert_independent_receipt_horizon(
    receipt,
    expected_watermark=horizon["watermark"],
    expected_cutoff=horizon["cutoff"],
    expected_lag_seconds=horizon["lag_seconds"],
)
PY
```

Capture a pre-natural post-target observation before restoring timers, then a
post-natural observation after the tick. `W8`/`C8` is the **post-tick external
independent horizon**: it is captured after the G7 natural service has proven
`LastTriggerUSec`, `ExecMainStartTimestamp`, `Result=success`, and
`ExecMainExitTimestamp`, from the real display watermark plus the exact cold-env
lag. It is not G1, is not captured before restore, and is never derived from a
receipt's self-report. The post-target observer independently reads the baseline
original N durable keys and current complete-source/complete-target sets. Compressed
sibling OIDs are mutable and are not compared to G1.

```bash
set -euo pipefail
cd /home/nwm/NWM
set -a
. /home/nwm/NWM/infra/env/node27-cold-residency.env
set +a
: "${NODE27_COLD_RESIDENCY_LAG_SECONDS:?cold lag is required}"
POST_NATURAL="$RUN_ROOT/census/post-natural-$RUN_STAMP.json"
test ! -e "$POST_NATURAL"
uv run --no-sync python -m scripts.node27_issue1895_post_target_observe \
  --baseline "$ORIGINAL_CENSUS" --output "$POST_NATURAL" --reviewed-sha "$REVIEWED_SHA" \
  --original-sha256 "$ORIGINAL_CENSUS_SHA256" \
  --lag-seconds "$NODE27_COLD_RESIDENCY_LAG_SECONDS" --display-env /home/nwm/NWM/infra/env/display.env
chmod 600 "$POST_NATURAL"
NEWLY="$(/home/nwm/NWM/.venv/bin/python -c 'import sys; from pathlib import Path; from packages.common.node27_issue1895_private_receipt import read_held_private_json; from packages.common.node27_issue1895_post_target import newly_terminal_keys; _pr, pre, _pf = read_held_private_json(Path(sys.argv[1]), label="G8 pre-natural", stage="post-target"); _po, post, _of = read_held_private_json(Path(sys.argv[2]), label="G8 post-natural", stage="post-target"); print("\n".join(newly_terminal_keys(pre_target_keys=pre["complete_target_keys"], post_target_keys=post["complete_target_keys"])))' "$PRE_NATURAL" "$POST_NATURAL")"
REMAINING="$(/home/nwm/NWM/.venv/bin/python -c 'import sys; from pathlib import Path; from packages.common.node27_issue1895_private_receipt import read_held_private_json; _raw, post, _facts = read_held_private_json(Path(sys.argv[1]), label="G8 post-natural remaining", stage="post-target"); print("\n".join(post["complete_source_keys"]))' "$POST_NATURAL")"
uv run --no-sync python -m scripts.node27_issue1895_group_reconcile \
  --baseline "$ORIGINAL_CENSUS" \
  --original-sha256 "$ORIGINAL_CENSUS_SHA256" \
  --observed "$POST_NATURAL" \
  --receipt "$NATURAL_RECEIPT" \
  --reviewed-sha "$REVIEWED_SHA" \
  --expected-cutoff "$(/home/nwm/NWM/.venv/bin/python -c 'import sys; from pathlib import Path; from packages.common.node27_issue1895_private_receipt import read_held_private_json; _raw, horizon, _facts = read_held_private_json(Path(sys.argv[1]), label="G8 watermark cutoff", stage="timer"); print(horizon["cutoff"])' "$W8_PATH")" \
  --expected-watermark "$(/home/nwm/NWM/.venv/bin/python -c 'import sys; from pathlib import Path; from packages.common.node27_issue1895_private_receipt import read_held_private_json; _raw, horizon, _facts = read_held_private_json(Path(sys.argv[1]), label="G8 watermark watermark", stage="timer"); print(horizon["watermark"])' "$W8_PATH")" \
  --invoked-unit nhms-node27-timeseries-compression.service \
  --remaining-all-source-keys "$REMAINING" \
  --newly-terminal-key "$NEWLY"
```

Broad `count(*)` over remaining hot compressed chunks is not acceptable: newly
terminal keys come from independent pre/post complete-target durable-set
difference, and remaining complete-source keys come from the post observation.
A natural no-op is legal only with an empty newly-terminal set, empty remaining
complete-source set, and shipping selected already_cold / empty deferred
semantics. A newly terminal eligible group, if one exists, must be the exact
migrated identity. `persist_baseline_groups` / `assert_exact_cold_groups`
compare durable keys only. `MOVED_GROUPS -ge REQUIRE_COUNT` is forbidden.

If the tick produced no receipt at all, or a `partial`, `recovery`,
`refused_lock`, or `in_progress` outcome, or any issue-owned failed unit, return
to the G4 quiesced state — do not continue and do not patch production. The poll
sleepe above only waits; `LastTriggerUSec` moving, `ExecMainStartTimestamp`
changing from the before value, a terminal `Result=success`, and the
bracketed receipt are the proof — never `sleep 1`/`inotifywait` pretending.

Closure order, in this exact sequence:

1. Post the schema-valid current-run live receipts (G1 census, G2 evidence
   identities, G3 oracle, G4 quiescence and budget, G5 installer plus
   pre-movement census, every G6 group receipt, G7 verification, G8 natural tick)
   and the final GO/NO-GO naming every deviation and every fired trigger.
2. Open the evidence PR, pass its gates, and **merge it while the shared OpenSpec
   change is still strict-valid**: re-run
   `openspec validate compressed-chunk-cold-tablespace-tiering --strict --no-interactive`
   on the merge commit.
3. Only then close #1895, and update/close #1891.
4. Archive the shared change in the immediate validated post-merge follow-up,
   after its own final strict validation gate. Archiving before the evidence
   merge would publish unimplemented behavior as done.

#### #1895 stop / NO-GO trigger table

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: historical rollout stop table; unexpected deployed state still requires stop/preserve and dedicated owner disposition

Every row has the same default action — **stop, keep all writers, timers and
lanes quiesced, preserve the topology, issue no later group and no timer
restoration, capture the current-run evidence, route a reviewed
owning-implementation response.** Only the two rows marked otherwise differ.

| Trigger | Detected by | Action |
|---------|-------------|--------|
| HEAD, worktree, or engine drift from `REVIEWED_SHA` / PG 15.2 / TimescaleDB 2.10.2 / pinned image | G0 re-check, `git status --porcelain`, `git rev-parse HEAD`, live `server_version`/`extversion`, `scripts/node27_external_contract_snapshot.py --check` | Stop; NO-GO; owning issue |
| Missing or extra census key: count != `REQUIRE_COUNT`, digest change, new eligible group | G1 and G5 `census_digest`, `group_keys` set equality | Stop; terminal NO-GO; never a subset |
| Inventory, parity, member, or source-preimage drift between the censuses | G5 pre-movement comparison; G6 receipt-vs-census binding | Stop; zero movement SQL |
| Target catalog, bind, host path, device identity, or runtime UID/GID drift | G5 receipt `readback`, `inspect_host_path()` re-observation, the exact `INSPECT_FORMAT` projection + `parse_container_exec_user`, G6 receipt `target` | Before a terminal `installed`: never operator rollback; if a live authority exists, re-run the exact same installer invocation so shipping `reconcile()` owns it. After terminal `installed`: stop; preserve; owning issue |
| Active writer, contended lifecycle/lane lock, unresolved intent sidecar | `systemctl --user show` MainPID/cgroup, `fuser`, receipt `outcome=refused_lock`, intent sidecar present | Stop; keep quiesced; reconcile intent first |
| RAID degraded/rebuilding/recovering/reshape/missing/spare/unknown; SMART not PASS on either member; backup missing PGDATA or an external target; capacity below `S + 2E` or below a per-group requirement | G2 envelopes, installer `evidence.health` / `evidence.backup` / `evidence.capacity`, G6 `capacity` | Stop; root-evidence or capacity NO-GO |
| Installer command failure, missing or drifted private recovery authority, non-root/non-0600 evidence, expired envelope | installer exit code, receipt `outcome=no_go`/`error`, `authority` presence/mode, `stat` on both paths | Authority live and no terminal receipt: re-run the same installer invocation for `reconcile()`-owned rollback; after a terminal receipt: stop; preserve; owning issue |
| Any command in this section exits non-zero | captured `rc` inside each bracket file | Stop; never re-run blind |
| Stale, missing, wrong-SHA, out-of-bracket, wrong-mode, wrong-outcome, or wrong-exit receipt | current-run binder in "Rollout conventions" | Stop; that group is not accepted; no later group |
| Mixed, unknown, or non-complete residency after movement | G6 `reconciliation`/`residency`, fresh `collect_residency_group` re-observation | Stop; preserve topology; owning issue (no move-back exists) |
| Filesystem reconciliation failure (free-space delta vs relation bytes, governance residual collapse) | G6 `scripts/node27_issue1895_fs_reconcile.py` vs receipt members; governance receipt blockers | Stop; governance NO-GO |
| Seq Scan or all-chunk decompression regression in a hot or cold plan | G7 `EXPLAIN (ANALYZE, BUFFERS)` scans | Stop; no preliminary GO |
| #1342 breach: buffers > 5000, SQL P95 > 300 ms, local API P95 > 500 ms, river-click P95 >= 2 s | G7 measured plan and latency values | Stop; no preliminary GO |
| MVT, river-click, publication, valid-times empty/regression, or GFS/IFS count shortfall | G7 API probes and catalog counts | Stop; display regression |
| Natural tick failure, post-tick external horizon mismatch, or an issue-owned failed unit | G8 `systemctl --user --failed`, natural receipt outcome, `assert_natural_receipt_identity` / `assert_independent_receipt_horizon` | Return to the G4 quiesced state; owning issue |

#### Rollback points

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: historical installer rollback limits, not authorization to rerun installer or delete live state

| Point | Legal rollback |
|-------|----------------|
| Before any mutation (G0–G4) | no-op: `$UNITS_ENABLE_STATE` does not exist yet and must not be referenced; close the window as NO-GO |
| After the writer drain (end of G4) | restore exactly the units recorded in `$UNITS_ENABLE_STATE` (enable plus `start` on each recorded `.timer`, never `enable --now`, never start a `.service`) |
| After env/unit assembly, before install (end of G4) | as above, plus leave `infra/env/node27-cold-residency.env` at its pre-window content (the reserve/UID keys added here authorize nothing until G5 and G6 bind them) |
| Install in progress with a **live** private authority (failed/interrupted) | **no operator action at all**: re-run the exact same installer invocation (same `--enforce` argv, same `--recovery-path`); shipping `reconcile()` owns the rollback. Accept only a terminal rollback receipt; there is no rollback CLI |
| Terminal `installed` (G5 onward, including a post-install pre-movement failure with zero groups moved) | stop and preserve: authority is closed/removed, no installer rollback, no path/catalog/bind deletion, writers stay quiesced, owning implementation issue |
| After any group moved (G6 onward) | stop and preserve: no installer rollback, no move-back entrypoint, no deletion of any referenced path/catalog/bind, writers stay quiesced |

## Timer cadence order (UTC)

**Current boundary:** governance, ordinary compression, retention and the
lifecycle mutex survive. R2 removed the cold leg and paired service budget
while preserving safe timeout/cadence ordering. R5.2 recorded the 2026-09-16
effective compression source/env/precheck and preserved original timer
active/enabled baseline plus deadline; it did not start a maintenance tick
or rebind governance/retention. This table records the old source assembly,
not an instruction to activate cold residency. Do not apply its
cold-dependent schedule/budget as a new deployment.

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section's cold leg, paired wall/cadence and cold env setup only
- retained_for: historical source coupling; normal maintenance and lifecycle mutex remain required

| Order | Timer                                        | OnCalendar         | Rationale |
|-------|----------------------------------------------|--------------------|-----------|
| 1     | `nhms-node27-resource-governance.timer`      | `04:10:00 UTC` daily | Governance audit captures unit/timer state and filesystem headroom before the mutating lanes run. |
| 2     | `nhms-node27-timeseries-compression.timer`   | `04:25:00 UTC` daily | Terminal-chunk compression then sequential cold residency. One 04:25 timer, no second cold-residency timer. Service wall 7842 s exceeds both wrappers plus systemd margin. |
| 3     | `nhms-node27-timeseries-retention.timer`     | `06:36:00 UTC` daily | Irreversible `drop_chunks`; starts after the worst-case sequential compression+cold service window (04:25 + 7842 s = 06:35:42). Lifecycle lock remains the overlap backstop. |

The ordering is an evidence-ordering and quiet-window choice, not a gate.
Retention consults no receipt produced by the other two timers — the
archive-completeness freshness dependency that once ordered this table died
with the archive lane (#1370). Cold residency does not get its own timer:
the 04:25 compression oneshot runs compression first, then
`scripts/node27_cold_residency_once.sh --enforce` (retired in 998433e16, #1895). The lifecycle mutex
`/tmp/nhms-node27-timeseries-lifecycle.lock` is acquired before any
lane-local flock. Catalog location, container bind and host path have
fixed production defaults; `NODE27_COLD_RESIDENCY_DEVICE_IDENTITY` has
no default and is mandatory for `--enforce` (Issue #1895 fills the live
value). `NODE27_COLD_RESIDENCY_CONTAINER_EXEC_UID` and `..._GID` have no
default either and are mandatory in **both** modes — see the next
subsection (#1929). Check what is actually enabled on the box with
`systemctl --user list-timers` before relying on the table.

### Cold-residency target writability probe (#1929)

Archive status:
- status: superseded
- current_authority: docs/runbooks/tier-node27-timeseries-storage.md (current retirement authority)
- superseded_by: openspec/changes/archive/2026-09-16-compressed-chunk-cold-tablespace-tiering/tasks.md
- status_since: 2026-09-13
- archive_scope: section
- retained_for: historical cold principal/preflight contract; no rollout dry-run or env provisioning

The runner proves the cold path is writable **as the PostgreSQL server's own
container principal**, never as an image user name. `docker exec --user postgres`
resolves through the image `/etc/passwd` to `1000:1000`, while the live `nhms-db`
container runs `--user 1005:1005` and its `/data/GHDC/nhms-cold-tablespace` is
`nwm:nwm` mode `0700` (§4.3.3) — so a name-based probe is refused by the mode bits
and fails a preflight that is otherwise healthy. That was the #1929 defect.

- **Mandatory, unassigned config.** `NODE27_COLD_RESIDENCY_CONTAINER_EXEC_UID`
  and `NODE27_COLD_RESIDENCY_CONTAINER_EXEC_GID` are required in **dry-run and
  enforce alike**, before any DB connection. Each must be a canonical decimal
  integer in `1..4294967294` (`2^32-2`, excluding root and the `(uid_t)-1`
  sentinel). Missing, empty, whitespace-padded, `+`/`-`, names, zero, negative,
  above-bound, or only one of the two keys refuses as `config`/`config`. The
  bound is enforced **before** conversion: a token longer than the bound's 10
  digits is refused by width, so CPython's 4300-digit `int()` limit can never
  surface as an untyped `ValueError` that skips the config tombstone, and the
  refusal summarizes such a token instead of echoing it (`error.reason` is capped
  at 256 characters by the receipt schema). The
  committed template ships both keys **commented with no value**; Issue #1895
  measures them fresh and writes them into the mode-0600 live env only.
- **One bounded observation.** A single inert
  `docker inspect --format '{"Mounts":{{json .Mounts}},"User":{{json .Config.User}}}'`
  supplies both the unique cold bind and `Config.User` inside the existing
  5-second and 64-KiB ceilings (no full inspect document, no raised ceiling).
  `--format` is a **Go text/template**, so keep it a JSON literal whose values
  come from `{{json X}}`. Never wrap the projection in the sprig/Helm `dict`
  helper: Docker has no such function, and the CLI fails client-side at exit 64
  with `function "dict" not defined` before the daemon is contacted, so every run
  would refuse on a healthy container.
- **Fresh equality, then probe as that exact pair.** Observed `Config.User` must
  equal the configured `uid:gid`, and only then does the runner execute
  `docker exec --user <uid>:<gid> nhms-db test -w
  /home/postgres/pgdata/tablespaces/nhms_cold` — argv, no shell. Missing/empty,
  named, UID-only, non-canonical, either-component-root, or mismatched identity
  refuses **before** the writability command. There is no `postgres`, root,
  image-default or UID-only fallback anywhere, and no second `Config.User` read:
  the descriptor-bound host identity before/after comparison stays the TOCTOU
  fence.
- **Evidence.** The observed pair is recorded in every schema `1.1` receipt
  target as `container_exec_uid`/`container_exec_gid`. A config refusal publishes
  a `1.1` tombstone with both fields present as **null** — never an echo of the
  expected config. Historical `1.0` receipts and intent sidecars stay readable
  (the schema accepts the `1.0`/`1.1` union; `1.0` target objects omit both
  fields), so pre-#1929 recovery authority is not stranded.
- **Ordering boundary.** #1929 must be deployed **before** the #1895 rollout
  dry-run: without it, both dry-run and enforce are refused at target preflight
  on the current node-27 configuration. Verify the live pair read-only first:

  ```bash
  # Both readings must agree with the two env keys; §4.3.3 records the last
  # measured pair. Never copy a value from this document into the live env.
  docker inspect nhms-db --format '{{.Config.User}}'
  stat -c '%u:%g %a' /data/GHDC/nhms-cold-tablespace
  ```

### Live-state notes (verified 2026-08-01)

Deployed env files live at `/home/nwm/NWM/infra/env/*.env` (gitignored, mode
0600). Read them on the box before quoting any value; these are the deltas
against the committed `.example` templates as of 2026-08-01:

- **Compression per-tick bound.** The committed template carries `=2` since
  #2425 re-derived it on 2026-09-18 for the narrow one-day geometry; before
  that it carried `=4` from #1237. The ACTIVE compression env today is the
  fence env
  `~/.local/state/issue1895-maintenance-retirement-95481481/config/node27-timeseries-compression.env`
  (bound `2` since Stage A, 2026-09-18);
  `/home/nwm/NWM/infra/env/node27-timeseries-compression.env` becomes the
  active one only after the D7 rebind (§ "Rebind to the repo unit").
  Still read the live value off the box before quoting it. See §4 "Per-tick
  capacity".
- **Compression chunk-selection lag.**
  `NODE27_TIMESERIES_COMPRESSION_LAG_SECONDS` reads `172800` (2 days) on the
  box (re-confirmed 2026-08-14). The template now also ships `172800` under
  #1985; its former `604800` (7 days) gap was a **recorded decision, not drift**:
  short-lag regime taken after the md0 outage left `/home` carrying the whole
  uncompressed steady state alone (backup `*.bak-lag7d-20260807`; rollback
  condition = md0 recovery restoring a separate device for large chunks). The
  regime, its peak-space arithmetic and the mandatory decompress-first rule
  for outage recovery are §4.3.2.1 — read that section before touching the
  value. #1237 neither judged nor changed the lag.
- **DB retention timer.** Not enabled as of the 2026-08-01 verification;
  enabled on 2026-08-14 (issue #1369 operator decision) at the committed
  06:36 UTC daily cadence with the archive gate `disabled` — since #1370 the
  only value the runner accepts. The 05:15 UTC figure below is the historical
  bringup cadence recorded in the 2026-08-14 receipts, not the current unit.
  That bringup's four live receipts ARE
  committed under
  `docs/runbooks/receipts/tier-node27-timeseries-storage/timeseries-retention/`
  (`retention-dryrun-20260814T095619Z.json`,
  `retention-enforce-20260814T095746Z.json`, and the two wrapper receipts
  `retention-20260814T095802Z.json` / `retention-20260814T095832Z.json`).
  As always, re-verify with `systemctl --user list-timers` before quoting the
  live state. See §8.1 "Current bringup state".
- **Retired-lane residue.** The archive tier's directories under
  `/data/GHDC/nwm-archive` and its per-lane log roots under `/home/nwm` are
  no longer written by anything. Removing them is optional operator cleanup
  with no procedure in this runbook; the committed receipts under
  `docs/runbooks/receipts/tier-node27-timeseries-storage/` are the retained
  evidence and stay in the repository.

## 4. Hypertable compression

Native TimescaleDB compression is the sole mechanism this milestone applies
to shrink the two hot hypertables (`hydro.river_timeseries` and
`met.forcing_station_timeseries`). Compression is applied to terminal chunks
only (age older than the configurable lag, default 7 d) by the receipted
runner (`scripts/node27_timeseries_compression.py`, `#851`), never to the
active write-target chunk. This section covers the fail-closed write guard
and the manual decompress procedure that pairs with it.

### Per-tick capacity (current: bound 3, re-derived 2026-11-26 in #3380; history from #2425 and #1237)

**Current decision (2026-11-26, #3380): `PER_TICK_BOUND=3`, newest-first
within a hypertable.** Template, pin test
(`tests/test_node27_timeseries_compression.py`), in-code direct-invocation
default (`packages/common/node27_timeseries_compression_budget.py`
`DEFAULT_COMPRESSION_PER_TICK_BOUND`) and the live env all carry `3`.

Measured inputs (node-27, 2026-11-26, the cluster rebuilt on 2026-11-05):

- **Chunk size.** `hydro.river_timeseries` day chunks are 41.8 GiB (44.9 GB)
  uncompressed, `met.forcing_station_timeseries` day chunks 2.6 GiB (2.8 GB).
- **Rate ≈ 11.3 s/GB, per-chunk overhead included.** Unit run times from the
  journal: 2026-11-20, 11-22 and 11-24 two river chunks (89.8 GB) in about
  1,015 s each = 11.3 s/GB; 2026-11-25 one river and one forcing chunk
  (47.8 GB) in 530 s = 11.1 s/GB; 11-21 and 11-23 about 48 s.
  The 55 s/GB of 2026-09-18 below was measured on the retired device.
- **Arrival.** One river and one forcing day chunk per day: 2 per day on
  average. The cutoff follows the display watermark, and on 2026-11-20, 11-22
  and 11-24 the watermark advanced by two days at once and stood still on the
  days between: four chunks became eligible on one tick and none on the next.
- **The failure bound 2 produced.** Two arrivals against two slots leave no
  slack. A chunk that is put off once is never selected again, because every
  later tick finds two newer eligible chunks: the forcing chunks of 2026-11-13,
  11-14, 11-19 and 11-20 stayed uncompressed (about 10 GiB) and would have
  stayed so until retention dropped them.
- **Not caused by the bound.** The uncompressed working set alternated by two
  river chunks (84 GiB) from day to day (#3379). That follows the two-day
  steps of the watermark and a third slot does not change it.

The constraints:

1. **Wall.** `Σ(selected GB) × rate + Σ fence_wait ≤ 3900 s` (wrapper wall, the
   whole tick). A tick after a one-day step is river + forcing + one overdue
   forcing chunk, about 50 GB, about 570 s; after a two-day step it is two
   river chunks + one forcing chunk, about 93 GB, about 1050 s. The worst
   selection is three river chunks: `3 × 44.9 GB × 11.3 s/GB ≈ 1520 s`.
2. **Throughput.** 3 slots against 2 arrivals a day on average: one slot a day is left for a
   chunk that was put off, taken newest-first within its hypertable.
3. **What the third slot adds as a risk.** The §4.11 tick-deadline guard puts a
   chunk off when more than 2700 s have elapsed before it would start
   (`wrapper wall − fence wait − cleanup margin`). With no fence wait and three
   river chunks at `t` seconds each, the wall is overrun only for
   `1300 < t ≤ 1350` (28.9–30 s/GB, 2.6 times today's rate); slower than that
   and the third chunk is put off instead. The band that exists for two chunks
   (`1950 < t ≤ 2700`) is unchanged. Fence waits open a second way that bound 2
   did not have: three river chunks overrun when `2t + w1 + w2 ≤ 2700` and
   `3t + w1 + w2 + w3 > 3900`, which at today's `t ≈ 507 s` needs more than
   2380 s of fence waits in one tick (each at most 900 s), i.e. a river backlog
   of three with the ingest fence held nearly the whole time for all three. An
   overrun rolls the running chunk back and is a failed unit, and the unit
   mails on failure (#3380 slice 1). A chunk that loses the lock wait costs its
   rewrite time plus `lock_timeout` (5 s): the lock is taken after the rewrite,
   so only the wait is bounded, not the work.

**Retention overlap.** Unchanged: a tick from 04:25Z ends long before the
06:36Z retention timer.

**Catch-up rule.** Unchanged: a compress timeout above the default still
requires `PER_TICK_BOUND=1` (§4.5).

**Timer cadence.** No change. Chunk count is set by the time dimension (one
day per chunk on both hypertables), not by ingest volume: two arrivals a day
on average, three slots in the one daily tick.

**Invalidation conditions for this derivation.** Re-derive when the chunk
interval of a governed hypertable changes; when a river day chunk grows or
the rate degrades so that three of them no longer fit the wall
(`3 × GB × s/GB > 3900 s`: at 44.9 GB that is 28.9 s/GB, at 11.3 s/GB it is
115 GB per chunk); when the wrapper wall / timeout / fence-wait values change
(including a §4.5 override window); when the retention window or either timer
changes; or when a hypertable joins or leaves the lane.

**Previous decision (2026-09-18, #2425): `PER_TICK_BOUND=2`.** The text from
here to "Selection order" is that derivation, kept as history; its inputs
(19–23 GB chunks, 55 s/GB, "1 arrival/day") are not today's, and its premise
that 2 slots exceed the arrival counted the river chunk only. That re-derivation replaced the 7-day-geometry numbers
further down (`bound=4`, ~6.0 s/GB, 2 arrivals/week), which stay as historical
evidence. Template, pin test (`tests/test_node27_timeseries_compression.py`),
in-code direct-invocation default
(`packages/common/node27_timeseries_compression_budget.py`
`DEFAULT_COMPRESSION_PER_TICK_BOUND`) and the live env all carried `2` until
2026-11-26.

Measured inputs (node-27):

- **Chunk size.** Narrow `hydro.river_timeseries` day chunks are 19–21 GB.
- **Rate ≈ 55 s/GB, per-chunk overhead included.** 2026-09-17 tick: 46.84 GB
  in 2593 s (timer start 04:25:32Z → receipt 05:08:45Z). 2026-09-18 bound-2
  run: `_hyper_9_153` + `_hyper_9_154` (20.2 + 21.0 = 41.13 GB) in 2241 s =
  54.5 s/GB. The old 6.0 s/GB figure is 7-day-chunk evidence and does not
  apply to this geometry.
- **Arrival.** 1 river day-chunk/day, plus ~1 forcing chunk/week.
- **The failure the old bound produced.** 2026-09-18: `bound=4` selected four
  river chunks (~78 GB); three committed, the fourth was `TERM`ed at the
  3900 s wrapper wall and rolled back → `rc=124`.

The two constraints:

1. **Wall.** `Σ(selected GB) × 55 s/GB + Σ fence_wait ≤ 3900 s` (wrapper wall;
   the whole tick, not one chunk). `Σ fence_wait` is the time actually spent
   waiting for the #2713 compression/ingest fence, at most
   `FENCE_WAIT_MS` per chunk; it is ~0 on a quiet database, and the §4.11
   tick-deadline guard defers the rest of the tick instead of starting a
   fence wait that no longer fits. `2 × 21 GB × 55 ≈ 2310 s` leaves ~1590 s for
   growth, the non-compress residual and fence waits; `4 × 20 GB × 55 ≈ 4400 s`
   does not fit — exactly the 2026-09-18 `rc=124`.
2. **Throughput.** `bound × 1 tick/day ≥` arrival. River takes both slots
   while it has ≥ 2 eligible chunks: 2/day compressed from the young end,
   1/day arriving, 1/day dropped by retention from the old end, so a river
   backlog shrinks by ~2 chunks/day net. After the 2026-09-18 bound-2 run
   (W = 2026-09-17T12:00Z) 14 eligible uncompressed river chunks remained,
   so the backlog drains ~2026-09-25. After that the steady state is 1
   arrival/day against 2 slots.

**Retention overlap.** A ≤ 2310 s tick from 04:25Z ends by ~05:04Z; even the
full 3941 s systemd wall (05:30:41Z) ends before the 06:36Z retention timer,
so `RETENTION_CONCURRENT_INVOCATION` needs a wall overrun, not a normal tick.

**Concurrent sessions eat the wall budget (2026-09-19).** The 55 s/GB figure
assumes a quiet database. The first Stage B run hit `rc=124`: one 23 GB
chunk took 47 min while #1988 read-only sessions were open, and it committed
15 s after the longest of them closed. The rerun with no operator sessions
did `_hyper_9_143` (23.04 GB) at ≈50 s/GB with `pg_blocking_pids` always
empty (receipt
`docs/runbooks/receipts/2026-09-18-issue-2285-2425-2360-service-restore/`
Stage B). A lock wait was not established (`log_lock_waits` was off; it is on
since 2026-11-26, #3380).
Operator rule: keep long-open transactions and full scans of the river
hypertables out of 04:25Z–05:30Z, and out of any manual compression run. An
open transaction holding `ACCESS SHARE` on a chunk can hold up the lock
`compress_chunk` takes to finish. Chunks now measure ~23 GB:
`2 × 23 × 55 ≈ 2530 s`, still inside the wall.

**Timer cadence.** No change. Chunk count is set by the time dimension (one
day), not by ingest volume, and 2 slots/day already exceed the 1/day
arrival.

**Selection order (#2425).** Within one hypertable the runner walks eligible
chunks newest `range_end` first; the hypertable order stays
`(schema, name)`, which since 2026-09-19 is `hydro.river_timeseries` →
`met.*` — `hydro.river_timeseries_legacy` was a member of that walk until
`000060` dropped it (see "legacy store" in `openspec/glossary.md`). Compression cutoff is `W − 2 d` and DB retention's is `W − 30 d` (since
2026-11-09, #3106; `W − 21 d` when the 2026-09-16/17 counts below were taken) on
the same display watermark W, so retention's drop set is always the OLDEST
prefix of compression's eligible set; oldest-first spent the slots on chunks
retention dropped the same day (2026-09-16: 4 of 4; 2026-09-17: 3 of 4).
Newest-first compresses chunks with ~28 days of life left (~19 at the old
21-day window).

**Retired risk: the legacy giant chunk (#1988).** This block described a
`rc=124` trajectory in which slot 2 selected the uncompressed 558 GB chunk
`_hyper_3_110_chunk` of `hydro.river_timeseries_legacy` once the river table ran
out of eligible chunks, with a bound-1 override as the remedy. It became
structurally impossible on 2026-09-19, when `000060` dropped the legacy table
(receipt
[`receipts/2026-09-19-i9-contract-window/README.md`](../../openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-09-19-i9-contract-window/README.md);
see "legacy store" in `openspec/glossary.md`);
the compression lane now walks only `hydro.river_timeseries` and `met.*`. Its
detection SQL named `river_timeseries_legacy` in an `IN`-list, which is now
simply a row that never matches, and its bound-1 remedy has nothing to protect
against. Do not run either; the block's history is in git.

The live env identification it relied on is still useful and is kept here: the
live compression env is the fence env
`~/.local/state/issue1895-maintenance-retirement-95481481/config/node27-timeseries-compression.env`
before the D7 rebind and `/home/nwm/NWM/infra/env/node27-timeseries-compression.env`
after it; `systemctl --user show -p Environment,ExecStart nhms-node27-timeseries-compression.service`
tells which: a fence `NODE27_TIMESERIES_COMPRESSION_ENV_FILE` and fence
`ExecStart` = before; an `/home/nwm/NWM` `ExecStart` with an empty
`Environment=` = after. Record any env change with the receipt of the next
tick.

**Invalidation conditions of the 2026-09-18 derivation (history; the current
ones are in the 2026-11-26 block above).** Re-derive when the chunk
interval changes, chunk size leaves the 19–21 GB band by more than the ~1590 s
wall margin allows (≈ 29 GB/chunk at 55 s/GB), the wrapper wall/timeout triple
changes (including a §4.5 override window), the retention window or timer
changes, or a hypertable joins or leaves the lane. **That last condition fired
on 2026-09-19**: `hydro.river_timeseries_legacy` left the lane when `000060`
dropped it (see "legacy store" in `openspec/glossary.md`). The bound-2 arithmetic above is not recomputed here — it was
derived from the narrow one-day chunks, which are unchanged; what the drop
removes is the legacy sibling that the retired risk block above guarded
against.

---

**Historical (#1237 / #2210 / #1985, 7-day and transition geometry;
superseded 2026-09-18 by the decision above).** Everything from here to
"4.0" is the record the current decision replaced. Its numbers are not
current inputs.

The measurements and 2-chunks/week arithmetic below are historical evidence
for 7-day chunk geometry, not a capacity guarantee after #2210. Once both
tables produce 3-day chunks, their steady arrival is approximately
`2 × 7 / 3` chunks/week, with transitional chunk boundaries possible. Recheck
per-chunk duration, whole-tick timeout and peak disk headroom on the new mix;
do not change lag or per-tick bounds solely from the smaller interval.

**One-day narrow-store transition (#1985, design D7; not a new live measurement).**
After expand, each canonical table supplies one terminal chunk/day: throughput
is **2/day < bound 4 × one daily tick**. Four narrow one-day chunks at about
7.5 minutes each take about 30 minutes, inside the unchanged **65-minute
whole-tick wall**, with room for the historical non-compress residual below.
The second constraint still matters: the design's worst mixed tick includes
one legacy 7-day chunk of 508 GB, about `508 × 6 s ≈ 51 min`, plus narrow
one-day chunks. Even two narrow chunks add about 15 minutes before overhead,
already exceeding 65 minutes; one adds about 7.5 minutes, leaving only about
6.5 minutes (the historical residual alone was about 380 seconds). That is
not a safe four-chunk catch-up recipe.

Therefore **compress the legacy backlog first under bound 1**, before expand,
using the controlled §4.5 procedure. After rename, legacy siblings are a
**write-frozen finite backlog**, never steady arrivals. The 2026-08-14 pair
(1836 seconds), approximately 6.0 s/GB and 380-second residual below remain
historical 7-day evidence, not measurements of the new geometry.
Re-derive both constraints after a chunk-interval change, retention-window
change, or timer disablement (which can build backlog). With that pre-expand
drain, the **daily timer remains sufficient; no cadence change** is required.
This is a template/runbook change only: it does not rewrite live node-27 env.

`NODE27_TIMESERIES_COMPRESSION_PER_TICK_BOUND` caps how many chunks one timer
tick compresses. **The decided value is 4** — a capacity target derived from
the measured inputs below, not an arbitrary default and not an after-the-fact
blessing of a July retune. Issue #1237 is the decision record. The committed
template (`infra/env/node27-timeseries-compression.example`) now ships `=4`
and a test pins that exact assignment line; the deployed
`/home/nwm/NWM/infra/env/node27-timeseries-compression.env` already ran `=4`
(verified on the box 2026-08-01 and 2026-08-14), so the decision moved the
template only and changed nothing on node-27. The former `5` vs `4`
template/live drift is resolved.

**The relation is dual — both constraints are mandatory.**

1. **Throughput.** `bound × 1 tick/day ≥ steady arrival of 2 terminal
   chunks/week`. The timer fires **once daily** (`OnCalendar=*-*-* 04:25:00
   UTC`, `infra/systemd/nhms-node27-timeseries-compression.timer:5`), so
   `bound=4` buys 28 chunk-slots/week against an arrival of 2 — **14×
   headroom**.
2. **Wall.** `Σ(selected chunk GB × 6.0 s) + ~380 s ≤
   NODE27_TIMESERIES_COMPRESSION_WRAPPER_WALL_SECONDS` (`3900`, the live
   default from `#1156`/`#1352`, no override installed). That wall bounds the
   **whole tick**, not one chunk, and the runner has no in-loop elapsed guard:
   overrunning it means the wrapper's `timeout` sends `TERM` mid-DDL.

   The `380 s` is the **measured 2026-08-14 non-compress residual**: the
   observed 1836 s tick minus the 1456 s the §4.5 estimator gives for that
   tick's pair. Note that §4.5's own "roughly 300 seconds of non-compress
   budget" is a *worst-case estimate* assembled from the per-leg timeout caps,
   and the 2026-08-14 measurement already exceeds it — use `380 s` here, and
   read the §4.5 number as an estimate the box has outgrown, not as a ceiling.
   Part of the residual also scales with chunk *count* (§4.5's enumeration
   includes per-chunk legs — a size measurement before **and** after each
   compress), so treat `380 s` as a floor for ticks selecting more than the
   measured pair, and the `≥281 GB` onset threshold below as correspondingly
   optimistic.

Measured inputs (node-27, read-only, 2026-08-14 unless noted). **The
arrival-rate, per-chunk-cost and chunk-count bullets below are 2026-08-14
measurements under the then-live 7-day chunk geometry and are historical;
the live geometry is 1 day (see the Backlog-ceiling bullet), so do not
reuse their 2/week arrival or 268–409 GB per-chunk figures for sizing.**

- **Arrival rate = 2/week.** Both hot hypertables use a 7-day
  `chunk_time_interval` with aligned range boundaries
  (`timescaledb_information.dimensions`; census 5 river / 6 forcing chunks),
  so two terminal chunks become eligible on the **same day, once a week**. The
  2026-08-14T04:25 tick receipt compressed exactly that pair
  (230 GB + 12.7 GB) in 30m36s — **1836 s measured**. The §4.5 estimator *as
  written* is `GB × 6.0 s` with no overhead term and predicts 1456 s for that
  pair, so the tick ran 380 s longer than the recipe. The `~380 s` residual in
  the wall constraint above is **back-solved from this single observation**
  (1836 − 1456); it is not an independent measurement of the non-compress
  legs, and a second measured pair should be used to confirm or replace it.
- **Backlog ceiling — CONDITIONAL, not physical (re-derived 2026-11-09,
  #3106).** Uncompressed stock is bounded by the compression cutoff, not by
  the DB retention window: a chunk stays uncompressed from the newest forecast
  valid time (W + forecast horizon) back to `W − 2 d` (compression lag), so
  with the current **1-day** `chunk_time_interval` on both hot tables ("Three-day
  chunk geometry" near the top of this runbook) the steady stock is about
  `(2 d + forecast horizon) / 1 d` chunks per hot table (in principle; only
  river is measured below). The DB retention window
  (30 days since 2026-11-09) does not enter: it is longer than the 2-day lag,
  so retention only ever drops chunks that were already compression-eligible.
  **The bound holds only while the compression timer runs and keeps up**; if
  compression stalls, the retention window becomes the only cap on
  uncompressed stock, and the 21 → 30 day change raises that worst case by
  about 9 chunks per hot table at 1-day geometry. On
  2026-11-09 the `10-18` river chunk was already compression-eligible but not
  yet compressed — a small backlog. Measured live 2026-11-09: **10** river
  uncompressed chunks (`10-18`..`10-27`), 1-day `chunk_time_interval` for both
  hot tables. The DB retention timer was disabled 2026-11-05..2026-11-09
  (disk-swap rebuild) and re-enabled 2026-11-09 by #3106; neither moves this
  bound. *Historical derivation:* the former "≤6 chunks" ceiling (≤3 per
  table) assumed 7-day chunks, the then-live 21-day window and the retention
  timer enabled 2026-08-14 (`#1369`); it does not describe current geometry.
- **Per-chunk cost.** Steady-state `hydro.river_timeseries` chunks measure
  268–409 GB → 1608–2454 s each at ~6.0 s/GB (§4.5). Therefore `3 river + 1
  forcing ≈ 3 × (1608…2454) + 76 + 380 = 5280–7818 s`, which **exceeds the
  3900 s wall** outright.
- **Live value was already 4**, so no operational change accompanies this
  decision.
- **Chunk count is decoupled from ingest volume.** Chunks are cut on the time
  dimension (7 d), so doubling ingest makes terminal chunks *bigger*, not more
  numerous. Growth pressure lands entirely on the per-chunk timeout budget
  (`#1156`/`#1352`), never on this bound.

**`bound=4` is a throughput ceiling, not redeemable single-tick capacity.** At
river chunk sizes the wall admits roughly **≤2 chunks in one tick**; the
weekly pair (1 river + 1 forcing ≈ 1836 s) clears it comfortably. Do not read
"4" as "four river chunks in one tick" — that selection dies on the wall.

**Catch-up does not depend on this bound.** Draining a real backlog is §4.5
"大 chunk 追赶": set `PER_TICK_BOUND=1` and raise the timeout/wall triple
(systemd drop-in first), one chunk per tick. Raising the bound is not a
catch-up tool and never was.

**No timer frequency change is required.** The main argument is the
decoupling above — a second daily tick would find no extra terminal chunks to
compress, because arrival is set by the 7-day chunk width, not by ingest
volume. The 14× throughput headroom is the secondary confirmation. No cadence
follow-up issue is opened.

Why the bound matters at all: uncompressed chunks piling up on the hot tier
was one of the two inputs to the 2026-07-25/26 `/home`-full incident (the
other being the archive root sharing the hot filesystem — see
`docs/adr/0002-node27-timeseries-hot-cold-tiering.md` "Amendment
(2026-07-26)").

**A backlog by itself invalidates the wall constraint — no config has to
change.** Selection is table-major: the catalog query orders by
`hypertable_schema, hypertable_name` and `_classify` walks each hypertable
newest `range_end` first (#2425; before 2026-09-18 it was oldest first), so
`hydro` sorts before `met` and **every** eligible river chunk is taken before
any forcing chunk,
so at `bound=4` any unattended tick holding **≥2 eligible river chunks** can
overrun the 3900 s wall while every chunk is still inside the normal
268–409 GB band: `2 river + 2 forcing` already exceeds it once river chunks
reach ≥281 GB. Detection must not wait for the receipt: a wall-`TERM`ed tick
writes **no receipt at all**, and `deferred` is empty in the receipts it does
write, so "`deferred` is non-empty" is **not** a signal for this. The signal
is the *state* — a tick would select ≥2 river chunks, i.e. roughly ≥1 week of
missed ticks (a §4.5 stop+mask override window, a §4.3.2 decompress pause, or
an outage). What an operator can actually check: the unit went `failed`
(`systemctl --user status` / `journalctl --user -u`; `rc=124` is the wall `TERM` — this is the
authority), **or** the receipt at
`NODE27_TIMESERIES_COMPRESSION_RECEIPT_PATH` is **stale** — its `generated_at`
predates the last timer trigger (`systemctl --user list-timers`). Receipt
*absence* is not a checkable signal: the path is a single shared file each
tick overwrites in place (see the §4.0 shared-receipt note below), so a
`TERM`ed tick leaves the previous clean receipt sitting at the path.
**In that state, set `NODE27_TIMESERIES_COMPRESSION_PER_TICK_BOUND=1` per
§4.5 before restarting the timer**, and let the daily timer drain one chunk
per tick.

**Invalidation conditions.** Re-derive from the two constraints above when any
of these change:

- `chunk_time_interval` on either hot hypertable (moves the arrival rate).
- A third hot hypertable joins the lane (moves the arrival rate).
- The compression timer is disabled or stops keeping up, or the compression
  lag changes (moves the backlog-ceiling bound; the old ≤6 premise tied to the
  DB retention timer/window is historical, see "Backlog ceiling" above).
- The wrapper wall / timeout budget changes, including a temporary §4.5
  override window (moves the wall constraint).
- **A backlog forms — ≥2 river chunks eligible in one tick** (paragraph
  above). This one is a *state*, not a config change: it does not move the
  derivation, it defeats the wall constraint at `bound=4` directly. Do not
  re-derive — drop to `PER_TICK_BOUND=1` per §4.5 before the timer runs again.
- Chunk boundaries de-align between the two hypertables. This spreads the two
  weekly terminals over different days and therefore **reduces** per-tick
  load — a safe direction, listed here only so it is not misread as a
  regression.

When retuning, read the live value off the box first and record the new value
with the receipt that justified it.

### 4.0 Controlled initial live run (`#1069`)

The first production compression is a one-chunk controlled operation, not a
normal timer tick. The recurring
`nhms-node27-timeseries-compression.service` remains the bounded wrapper
`--enforce` lane used only by its timer and never consumes the one-off replay
plan. A qualifying replay is instead owned by the separate no-timer
`nhms-node27-timeseries-compression-replay.service`. Its `ExecStart` pins the
reviewed run-plan, ledger, terminal and run-scoped finalizer-state paths; its
`ExecStopPost --finalize-only` is the outer CAS backstop. Direct operator invocation of the
legacy runner wrapper **without** `--enforce` remains dry-run. A contended wrapper
publishes a mode-0600, schema-valid `outcome=refused_lock` receipt with empty
`selected`/`deferred`/`skipped`, null/zero totals, no DB call, and a redacted
stderr diagnostic; this deliberately replaces a stale shared receipt.

Run this sequence only from an ff-only-synchronized, tracked-clean node-27
worktree whose SHA is the reviewed #1069 head. The supervisor and verifier both
bind the terminal to the authorization-pinned lineage by exact equality: they
`git rev-parse --verify refs/remotes/origin/feat/issue-1069-live-compression`
and require it to equal the immutable `mutation_head_sha`. That remote-tracking
ref advances only on `git fetch` (a `git pull --ff-only` fetches first, so it
suffices) — a worktree checked out to the right SHA by any means that leaves the
remote ref stale still fails provenance. This is fail-closed and the replay is
one-shot, so **before starting the replay service, fetch node-27 to the exact
head and confirm the remote ref resolves to it**:

```bash
cd /home/nwm/NWM && git status --porcelain   # must be clean of tracked changes
git fetch origin feat/issue-1069-live-compression
git rev-parse --verify refs/remotes/origin/feat/issue-1069-live-compression
# ^ must equal the run plan's mutation_head_sha before the service starts.
```

Never `git stash pop` and never touch the gitignored `.nhms-issue*-live/`
evidence directories during the sync. Keep all generated evidence under
`/home/nwm/NWM/.nhms-issue1069-live/` mode 0600. Never print or commit the
writer password/full DSN, run shell tracing, dump the environment, or place a
credential in process argv.

1. Capture preflight JSON binding node-27, repository path/SHA, UTC time,
   PostgreSQL/TimescaleDB versions, `dbname=nhms`, instance
   `node27-primary-pg15`, container/service state, exact pre-run unit state,
   and the three deployed #852 write-guard sites. Source the existing ingest
   writer credential into the canonical untracked
   `infra/env/node27-timeseries-compression.env` and require mode 0600. The
   evidence records only host/port/dbname/current user, redacted connection
   identity, and privilege booleans.
2. Record the role truth exactly: `current_user=nhms`, `rolsuper=true`,
   `rolcreaterole=true`, `rolcreatedb=true`, ownership of both target
   hypertables, and EXECUTE on installed
   `compress_chunk(regclass,boolean)`. Do not call it least privilege. Do not
   create/alter/grant a role and do not use `nhms_display_ro`.
3. Before migration, write a custom-format schema-only `pg_dump`. Retain its
   descriptor identity. The supervisor resolves PG15 `pg_restore` inside the
   `nhms-db` container (the host has no `pg_restore`) and streams
   `--version`/`--list` under independent stdout/stderr ceilings. Record the
   container image ID, binary realpath/version/hash, concrete argv, dump
   descriptor digest, exit 0 and bounded output identities.
   Also capture timestamped canonical JSON for the two target tables' exact
   pre-migration catalog. This dump is forensic DDL inventory, not a data
   backup, restore drill, or compressed-storage rollback.

   Before the live replay, run the read-only host-contract dry-probe, so a
   drifted image/realpath/systemd/PG version is caught here rather than burning
   the one-shot replay window at preflight. Until a timer or CI workflow is
   installed (operator-gated, §4.4), **this step is the SOLE pre-mutation
   interception point** for external-contract drift. Run the committed probe
   FIRST and continue only on exit 0:

   ```bash
   set -a; . infra/env/node27-timeseries-compression-replay.env; set +a
   export XDG_RUNTIME_DIR=/run/user/$(id -u)
   uv run python scripts/node27_external_contract_snapshot.py --check; echo "exit=$?"
   # exit 0 -> continue.  Any non-zero exit stops the run: see §4.4 for the
   # exit-code table (2 usage / 3 drift / 4 misalignment / 5 probe failure)
   # and the drift-handling loop.  Never "just update the fixture" here.
   ```

   If the script is unavailable (e.g. an older checkout), fall back to the
   manual trio it replaced — it covers the container leg only, so a systemd /
   server-version drift stays undetected until preflight:

   ```bash
   docker inspect --format='{{.Image}}' nhms-db          # -> sha256:...
   docker exec nhms-db /usr/bin/readlink -f /usr/bin/pg_restore
                                                         # -> /usr/share/postgresql-common/pg_wrapper
   docker exec nhms-db /usr/bin/pg_restore --version     # -> pg_restore (PostgreSQL) 15.2
   ```

   `readlink -f /usr/bin/pg_restore` resolves to the `pg_wrapper` dispatcher,
   NOT `/usr/bin/pg_restore` (which is a symlink to it); the supervisor binds
   that wrapper realpath plus its sha256 and the image ID, and binds the dump
   descriptor digest at run time against the freshly written schema dump. Stop
   before live execution if the realpath, image, or version differ.
4. Capture the original autopipe/compression timer+service enabled/active/sub,
   `MainPID`, result and bounded journal. Stop only the autopipe timer. Require
   `MainPID=0`, no activating/running autopipe process, and no live writer or
   conflicting lock on either target/chosen chunk. A pre-existing failed
   autopipe service with `MainPID=0` is preserved; do not `reset-failed` to
   manufacture a clean state.
5. Apply `db/migrations/000047_hypertable_compression_settings.sql` with
   `ON_ERROR_STOP=1`. Only after exit 0, apply the same file a second time.
   The two canonical post-apply catalog documents must be byte-identical and
   must contain exactly D3's indexed segment/order columns, both hypertables
   compression-enabled, and no compression-policy job. A nonzero first apply
   stops the run; repairing partial DDL is separately authorized.
6. Create this lane's own log directory FIRST — no shared install step creates
   it, and neither unit can create it for itself:

   ```bash
   mkdir -p ~/node27-timeseries-compression-logs
   ```

   Then install the committed recurring service/timer and replay service byte-for-byte under
   `~/.config/systemd/user/`, verify both file hashes, `daemon-reload`. The replay
   unit refuses to start — a clean systemd condition failure — until the run-plan,
   the replay env, AND the `~/node27-timeseries-compression-logs` directory
   created at the start of this step all exist: systemd must open the
   `StandardOutput=append:` log targets BEFORE
   `ExecStartPre` runs, so the log directory can never be created by the unit itself
   (measured on node-27 as `status=209/STDOUT` without the guard). Then run
   `systemctl --user enable nhms-node27-timeseries-compression.timer` **without
   `--now`**. Require `is-enabled=enabled` while timer and service stay
   inactive throughout this issue. Copy
   `infra/env/node27-timeseries-compression-replay.example` to the untracked
   mode-0600 replay env, replace its placeholders, and verify the reviewed
   run-plan plus expected stale-terminal digest before starting the no-timer
   replay service exactly once. The run-plan is not hand-authored: emit it with
   the committed author, whose ten command argvs match the supervisor's
   exact-argv contract and whose twelve captures are real invocations of the
   committed read-only capture-producer (each producing a verifier-content-valid
   evidence document — never a placeholder). Author it, pin its digest into the
   replay env `NODE27_COMPRESSION_RUN_PLAN_SHA256`, and place it at the pinned
   path:

   ```bash
   .venv/bin/python -m scripts.node27_timeseries_compression_plan_author \
     --mutation-head-sha "$(git rev-parse --verify \
       refs/remotes/origin/feat/issue-1069-live-compression)" \
     --output /home/nwm/node27-timeseries-compression-replay/run-plan.json
   # prints run_plan_id + sha256; the printed sha256 is the run-plan digest pin.
   ```

   The command above uses the canonical defaults and is unaffected, but any custom
   `--root`, `--repo` or `--schema-dump-host` must be a canonical absolute path — no
   trailing slash, no duplicate or dot segments; the plan author refuses anything else
   (the verifier compares recorded plan paths verbatim, so a non-canonical root or host
   dump path would author a plan whose bundle fails verification later with an unrelated
   message, and a `..` component aborts inside the one-shot replay window instead).
   `--schema-dump-container` is deliberately **not** canonicality-guarded at authoring
   time: it is a container-internal path checked only by verbatim-symmetric textual
   comparisons — the verifier's containment/shape argv gates, a whole-argv
   exact-equality gate, and on the supervisor side the mirror gate, the pre-spawn
   capture-argv gate and verbatim argv-tail extraction — so it cannot produce that
   false refusal. Those gates do judge containment in the pinned container dump path
   prefix `/var/lib/postgresql/` (that prefix plus no `..` component, one shared
   predicate in `packages/common/node27_container_contract.py`), so a traversal spelling
   such as `/var/lib/postgresql/../../../etc/shadow` is refused — textually, without
   rewriting the recorded value.

   Its own active state and `MainPID` are expected
   while every checkpoint still proves the recurring service/timer inactive.
   `Persistent=true` means starting the timer
   can catch up the missed 04:25 event and create an unauthorized second batch.
   Before the live start, retain one real JSON journal sample from both user
   units and inspect its field shape:

   ```bash
   journalctl --user \
     --user-unit=nhms-node27-timeseries-compression.service \
     --user-unit=nhms-node27-timeseries-compression-replay.service \
     --output=json --no-pager --lines=50 > /tmp/issue1069-user-journal-shape.jsonl
   jq -c '{_SYSTEMD_USER_UNIT,USER_UNIT,_SYSTEMD_UNIT,UNIT,
     _SYSTEMD_INVOCATION_ID,INVOCATION_ID}' \
     /tmp/issue1069-user-journal-shape.jsonl
   ```

   Inspect `_SYSTEMD_USER_UNIT` and `USER_UNIT` independently. Either field may
   exactly identify the governed child, so `_SYSTEMD_USER_UNIT=init.scope`
   cannot hide a governed `USER_UNIT`. If they name different governed units,
   stop on the conflict. `_SYSTEMD_UNIT=user@<uid>.service` is user-manager
   context, not the child service. Only records lacking both user-unit fields
   may use an exact, unambiguous governed `_SYSTEMD_UNIT`/`UNIT` fallback. Stop
   before live execution if the host journal cannot satisfy this contract.
7. Independently reproduce the runner's exact catalog predicate/order with
   lag 604800 and bound 1. Freeze compact sorted JSON for the selected identity
   tuple `(hypertable_schema, hypertable_name, chunk_schema, chunk_name,
   range_start, range_end)` and its sha256. The selection must be one terminal
   `hydro.river_timeseries` chunk, more than ten minutes outside the cutoff,
   `pg_total_relation_size <= 8589934592`, with at least 322122547200 free
   filesystem bytes. Stop on any mismatch.
8. Invoke the wrapper once without `--enforce` using a task-specific receipt.
   Require a clean dry-run, exact bound-1 tuple, every `after_bytes=null`, no
   catalog mutation and no service activation. Immediately repeat the
   independent selector query and require the same selector hash.
9. The sole authorized mutation is one direct wrapper invocation with literal
   `--enforce`, the same env/lag/bound/lock, a distinct receipt, and an external
   900-second timeout. Do not use the timer or call `compress_chunk` manually.
   A timeout, partial result, scope mismatch or null/error `after_bytes` is
   terminal failed evidence and does not authorize a retry.
   **Scope of this ban:** it governs this one-shot gated first-enforce
   evidence protocol only. Incident catch-up on an already-live lane is a
   different situation with its own ordered procedure — see §4.5
   "大 chunk 追赶". Neither section overrides the other: §4.0 stays the
   forensic first-enforce contract, §4.5 stays the catch-up contract, and a
   manual `compress_chunk` remains banned here outright and is the documented
   last resort there.
10. Capture both-table pre/post snapshots with `hypertable_size(regclass)`
    (acceptance size), parent `pg_total_relation_size` (diagnostic only),
    compressed/uncompressed counts, and compressed sibling names/sizes. One
    selected chunk must become compressed; selected and combined hypertable
    bytes must decrease. It is truthful and expected that the met table can
    remain settings-only with compressed count zero in this bounded batch.
    On node-27's TimescaleDB 2.10.2, resolve the sibling by joining origin and
    sibling rows in `_timescaledb_catalog.chunk` through
    `origin.compressed_chunk_id`; the 2.10 information view does not expose
    `compressed_chunk_schema` or `compressed_chunk_name` columns.
    The receipt and post snapshot are separate measurement instants:
    `pg_total_relation_size` includes one-page FSM/VM growth. Require exact
    sibling identity, both measurements below the origin size, and at most
    1 MiB absolute receipt-to-snapshot drift; do not require byte identity or
    rerun compression to chase an 8 KiB auxiliary-page change.

The representative performance proof uses production query construction, not
handwritten lookalikes. For the selected hydro chunk, freeze a nonempty
production-valid `q_down` identity. Curve capture calls the public
`PsycopgForecastStore.forecast_series`, records the exact statement/params
sent by that production owner, and hashes
`packages/common/forecast_store.py`. MVT capture imports
`postgis_tile_sql("hydro")`, uses the same parameter construction as
`hydro_display._postgis_tile_params` at deterministic z=9, and hashes both
source files. Curve result bytes are compact sorted UTF-8 JSON plus a trailing
newline; MVT result bytes are recorded as hex and hashed as decoded raw bytea.

For each query and each phase, use a new read-only connection: retain the first
execution as cold-biased information, perform two warmups (up to five while
reads remain), then record exactly seven `EXPLAIN (ANALYZE, BUFFERS, VERBOSE,
FORMAT JSON)` samples. Before/after cache classes must match. The median is sorted
sample 4; p95 is sample 7. Gates are
`after_median <= max(1.5*before_median, before_median+100)` and
`after_p95 <= max(2*before_p95, before_p95+250)`. Result rows/bytes/hash must be
identical, concurrent-load sampling stable, and each after plan must contain a
`Custom Scan` whose normalized provider is exactly `DecompressChunk` and whose
own nonempty `Schema`, `Relation Name`, and `Alias` exactly bind the selected
origin or compressed sibling on the same node. Filter text, suffixes and
child-node relations do not qualify. The seven-day curve is an overlap probe: its half-open request
must overlap the selected half-open chunk. A request starting at the chunk's
exclusive end, or otherwise wholly outside it, fails.

Use the committed read-only capture helper; do not recreate the benchmark with
ad-hoc SQL or JSON. It accepts the DB credential only through the environment,
derives both statements/binds from production source, and writes mode-0600
artifacts. Both queries, both read-only connections, every statement/activity
probe and result fetch share one absolute 900-second monotonic deadline;
connections use `connect_timeout=10`, statements use the remaining deadline,
and rows, result bytes and plans are capped while being produced. The after
invocation requires the immutable before slice and emits the merged verifier
input:

```bash
set -a
. infra/env/node27-timeseries-compression.env
set +a

uv run python scripts/node27_timeseries_compression_benchmark.py \
  --phase before \
  --output "$RUN/benchmark-before.json" \
  --curve-basin-version-id basins_heihe_vbasins \
  --curve-river-segment-id basins_heihe_shud_reach_000001 \
  --curve-river-network-version-id basins_heihe_rivnet_vbasins \
  --curve-issue-time 2026-05-31T06:00:00Z \
  --curve-end-time 2026-06-07T06:00:00Z \
  --curve-scenario forecast_gfs_deterministic \
  --mvt-run-id fcst_gfs_2026053106_basins_heihe_shud \
  --mvt-basin-version-id basins_heihe_vbasins \
  --mvt-river-network-version-id basins_heihe_rivnet_vbasins \
  --mvt-valid-time 2026-05-31T06:00:00Z \
  --mvt-z 9 --mvt-x 399 --mvt-y 189

uv run python scripts/node27_timeseries_compression_benchmark.py \
  --phase after \
  --before-path "$RUN/benchmark-before.json" \
  --output "$RUN/benchmarks.json" \
  --curve-basin-version-id basins_heihe_vbasins \
  --curve-river-segment-id basins_heihe_shud_reach_000001 \
  --curve-river-network-version-id basins_heihe_rivnet_vbasins \
  --curve-issue-time 2026-05-31T06:00:00Z \
  --curve-end-time 2026-06-07T06:00:00Z \
  --curve-scenario forecast_gfs_deterministic \
  --mvt-run-id fcst_gfs_2026053106_basins_heihe_shud \
  --mvt-basin-version-id basins_heihe_vbasins \
  --mvt-river-network-version-id basins_heihe_rivnet_vbasins \
  --mvt-valid-time 2026-05-31T06:00:00Z \
  --mvt-z 9 --mvt-x 399 --mvt-y 189
```

#### 4.0.1 Independent terminal evidence bundle

`scripts/node27_timeseries_compression_live_evidence.py` has no DB connection,
command-execution, or mutation entrypoint. It reads one supervisor bundle,
resolves the complete transitive artifact graph before any output write,
freezes normalized path and inode aliases, verifies exact byte counts/sha256,
and validates both
runner receipts, recomputes selector hashes, D3 settings, totals, size/count
deltas, raw query/result hashes, median/p95 thresholds, and plan binding, then
atomically publishes the terminal envelope against
`schemas/timeseries_compression_live_evidence.schema.json`. A current
qualifying terminal is version `3.0` with `qualifies_task_4_5=true`. Historical
version `2.0` terminals remain schema-readable only as superseded evidence and
cannot set that discriminator.

The terminal distinguishes immutable `mutation_head_sha` from the later
`verifier_head_sha`. Preflight is captured before mutation and binds the
former; both runner receipts must be version `2.0` and independently bind that
same SHA before any DB call. Version `1.0` receipts remain readable historical
operational evidence but cannot satisfy this terminal contract. A
post-mutation preflight rewrite is invalid. Selection uses two distinct
artifact references: one immediately after dry-run and one within 60 seconds
before enforce. Each contains its observation time, cutoff, complete ordered
candidate list and selected tuple. Benchmark phases persist every actual
positional or named bind, the cold execution, two to five warmups, activity
samples, and seven measured execution/plan records. Every after plan must
independently bind the selected `DecompressChunk`.

Every bundle artifact reference is exactly
`{"path":"/absolute/path","sha256":"<lowercase-64hex>","bytes":N}` and
must name a regular non-symlink file. Canonical embedded JSON hashes are
`jq -cS` UTF-8 including its trailing newline. The bundle has these exact
top-level keys: `schema_version`, `issue`, `generated_at`, `node`,
`mutation_head_sha`, `verifier_head_sha`, `database_identity`,
`authorization`, `execution`, `recovery`, `preflight`, `migration`,
`selection`, `receipts`, `sizes`, `catalog`, `benchmarks`, `cleanup`,
`out_of_scope`.

Referenced JSON contracts are:

- `execution.run_plan` is the immutable concrete command/checkpoint plan and
  `execution.ledger` is the append-only producer truth. The verifier recomputes
  the plan hash, exact event state machine, cursor continuity and every
  produced artifact association from ledger events. The five `*_invocation`
  keys are mandatory v3 bundle contents, not optional legacy leftovers:
  `recovery.invocation`, `migration.first_invocation`,
  `migration.second_invocation`, `receipts.dry_run_invocation` and
  `receipts.enforce_invocation`. Each carries the contract its schema
  `description` states.
  Required — by the verifier's exact-key check on the input bundle, and by
  this schema in a v3 qualifying (non-failure) terminal document. The
  invocation semantics inside the value — argv, exit code, timings — are
  never interpreted, and the verifier re-derives this slot from
  `execution.ledger` rather than copying what was authored here; the
  committed bundle author already writes that same ledger reference into
  this slot, so on its output the authored and terminal values coincide. The
  value is not otherwise inert: when it is exactly a `{path, sha256, bytes}`
  mapping it becomes an artifact-closure node — the file must exist as a
  regular non-symlink whose `sha256`/`bytes` match, and if it parses as JSON
  it is complexity-bounded and its own nested artifact references are
  resolved transitively — and it is retained, deduplicated by normalized
  path, in the terminal `source_manifest`. A value of any other shape — a
  mapping with extra or missing keys, a mapping that wraps a reference, a bare
  string, `null` — is rejected by the verifier's input-shape check inside
  `verify_bundle`, which names this slot: the run fails closed and never
  qualifies. When the verifier CLI resolves the artifact closure ahead of
  `verify_bundle`, a wrapper around an unavailable reference may fail first at
  that closure node instead, which is fail-closed all the same.
- `recovery.preflight`: separately authorized replay preflight with capture
  time, node-27/mutation-SHA/database identity, at least 300 GiB free space,
  `before_compressed=true`, positive row count, and the exact six-field target
  `_timescaledb_internal._hyper_3_7_chunk` covering
  `[2026-05-28T00:00:00Z, 2026-06-04T00:00:00Z)`;
  `recovery.receipt` is a different artifact with decompression start/finish,
  exit zero, exact returned relation, `after_compressed=false`, and the same
  row count. Both artifacts bind the same mutation SHA/database/node.
- `preflight.evidence`: the facts in steps 1–4, including exact role booleans,
  guard presence, quiescence and inactive compression units;
  `preflight.schema_dump` is streamed under a practical byte cap. The verifier
  validates the supervisor's container-bound PG15 `pg_restore --version/--list`
  identity, bounded stdout/stderr hashes, tool/container identity, exit status
  and entries in `preflight.schema_dump_list`; it does not execute a tool.
  `preflight.catalog_before` is
  its timestamped canonical catalog neighbor.
- `migration.catalog_after_first|second` and `catalog.post`:
  `{"hypertables":{"hydro.river_timeseries":true,
  "met.forcing_station_timeseries":true},"compression_settings":[...],
  "policy_jobs":[]}`. Each setting row has exactly schema/table/`attname`,
  `segmentby_column_index`, `orderby_column_index`, `orderby_asc`, and
  `orderby_nullsfirst`, in the D3 order pinned by the fixture.
- `selection.post_dry_run|pre_enforce`: distinct timestamped
  artifacts containing cutoff, free bytes, complete ordered candidates and
  the bound-1 selected tuple. Their selected identities must match both runner
  receipts; the pre-enforce observation is at most 60 seconds before enforce.
- `sizes.pre|post`: `tables` keyed by both D3 hypertables, plus the selected
  origin's pre-enforce uncompressed index (`-1`). Each row has
  `hypertable_size`, `parent_relation_size`, `compressed_chunks`,
  `uncompressed_chunks`, and `compressed_relations`. Each compressed relation
  binds `origin_chunk_schema`/`origin_chunk_name` to its sibling
  `schema`/`name` and measured `bytes`.
- `benchmarks.evidence`: exactly `curve`, then `mvt`. Each stores source refs,
  exact `query_text` + sha256, every non-secret positional/named bind,
  before/after raw result payload + identity, cold execution, two to five
  warmups, activity samples, and seven measurements with raw plan/timing/buffer
  fields. Curve payload is a JSON row array; MVT payload is nonempty even-
  length hex.
- `cleanup.evidence`: autopipe restored, compression timer enabled/inactive,
  compression service inactive with activation count zero, and installed unit
  hashes matching the repository.

The version-3 supervisor ledger derives exactly two migration applies, one
recovery decompression, one dry-run, one enforce, one dump, two container
`pg_restore` probes and before/after benchmark children. Replay-supervisor
activation is exactly one; recurring compression-service activation,
retention, drill, role and compute role mutation counts are zero. Each event carries
a unique ID, concrete argv, PID, strict UTC/monotonic interval, bounded output
identity, exit, mutation SHA/database/run-plan/run identity and artifact
associations. Raw activity, relation-lock, canonical user-unit `systemctl show`
and cursor-bounded journal artifacts are captured before/after every mutation
and at preflight/postflight/cleanup. Acceptance means “controlled lane executed
exactly once with no observed conflict”. The operator attests that they are the
sole DB user during the window; this is a trust prerequisite and is not
database-audit proof of absolute direct-SQL bypass absence. The global
chronology is one non-overlapping chain from dump/catalog-before through both
migrations, recovery, compression preflight, dry-run, before benchmark,
pre-enforce selector, enforce, post snapshots/benchmark, cleanup and audit
capture. All boundaries are strict (`<`) and snapshot IDs are unique. Output
paths must be disjoint from the bundle and the complete recursively retained
graph by normalized path and inode; the terminal manifest equals that closure,
and publication is followed by revalidation. A safe known destination is
atomically replaced with a versioned failed/indeterminate tombstone on failure;
an unsafe, unknown, symlinked or input-alias destination is untouched.
After closure/disjointness validation and freezing the old output identity,
an inability to establish bundle provenance invalidates any prior PASS with a
schema-valid version-3 nonqualifying tombstone. That tombstone declares
`provenance_state=unavailable` and records only its safe failure stage/reason,
the expected old output identity, and an independently established verifier
SHA when available; it must not invent run or mutation identity. Failures
before that safety boundary do not create a gate, intent, lock, or terminal.

The replay env must externally pin the descriptor-read run plan with
`NODE27_COMPRESSION_RUN_PLAN_SHA256`; the supervisor checks that digest before
JSON parsing, recomputes `run_plan_id`, then requires a clean
`/home/nwm/NWM` checkout whose `HEAD`, reviewed origin ref, and GitHub origin
lineage all bind the mutation SHA. Every command kind has one canonical argv
contract; changing only its executable to `/bin/true` is a hard failure. Every
semantic output has exactly one planned producer. Child associations are
limited to files their exact argv writes (`pg_dump --file`, the committed
bounded decompression producer `--receipt-path`, runner `--receipt-path`, and
benchmark `--output`). The decompression producer verifies the exact compressed
target and positive row count, executes one timeout-bounded
`decompress_chunk`, reconciles returned relation/uncompressed state/row parity,
and atomically emits the recovery receipt; uncertainty emits indeterminate
evidence and is never automatically retried. Preflight, dump-list,
catalog, selector, size and cleanup documents are separate supervisor capture
steps: each runs its immutable-plan probe, requires its output to be absent,
atomically publishes that probe's stdout, then ledgers path, byte count,
digest, device and inode. Ledger order proves each capture occurred at its
true pre/post state-machine boundary rather than being prewritten or attached
to an unrelated child.
The verifier rechecks that descriptor identity, so replacing a file with the
same bytes still fails. Supervisor checkpoint observations use the same
descriptor-bound form.

Replay activation count is derived, not authored: systemd supplies
`INVOCATION_ID`, every ledger event carries it, and canonical replay
`systemctl show` must report the canonical executing `Type=oneshot` state
`activating/start`, that same non-empty ID, the
current supervisor `MainPID`, and non-empty UTC/nonzero monotonic start
timestamps. This one current manager identity contributes the count of one.
Cursor-bounded journal is negative evidence only: arbitrary rows for that same
ID do not increase the count, while any other replay ID or any recurring-unit
activation fails closed. Failure
finalizer state retains `mutation_head_sha`, and every provenance-bound
failure tombstone must publish that same SHA across normal failure,
`ExecStopPost`, repeated-finalizer, and publish-race paths.
Git lineage probes and every success/failure CAS publication acquire their
process group or publish lock under the same finite wall. The 900-second main
wall creates a shorter operation wall that reserves TERM/KILL/drain plus
terminal lock/CAS/finalizer time; Git, cursor, checkpoints, captures, DB
producer and every child receive only that operation wall. Held locks time out
without overwriting a newer terminal. Finalizer/failure-publication intent is
retained on lock timeout and consumed only after replacement or proof that a
newer inode/digest won, allowing one bounded `ExecStopPost` retry.

The terminal is not authoritative whenever the adjacent
`.terminal.json.failure-intent/` state is pending. Every readiness/failure/
success path follows one bounded lock order: `.terminal.json.intent-gate.lock`
first, then `.terminal.json.publish.lock` when terminal access is needed.
`read_authoritative_terminal()` follows that order and rejects pending or
malformed durable state before reading the terminal.

The gate's lock object and its state document are deliberately separate files.
`.terminal.json.intent-gate.lock` is contentless: it exists only to serialize
the state machine and to give the intent sidecar a stable `(device, inode)`
anchor. Gate state lives in `.terminal.json.intent-gate.json`, which is written
to a temporary sibling, fsynced, and atomically renamed into place under the
held lock, then parent-fsynced. No gate transition is therefore ever partially
durable: a crash leaves either the previous complete document or the next one.
Nothing binds to the state document's inode, which changes on every transition.
An absent state document and a canonical `idle` document mean the same thing.

`packages/common/compression_terminal_state.py` is the single owner of this
state machine. The live verifier, replay supervisor, normal failure path and
systemd `ExecStopPost` finalizer all call that shared API; the supervisor does
not open the publication lock or replace the terminal directly. Finalizer
state freezes the stale terminal's device, inode, byte count and digest plus
run/mutation SHA. A pending unavailable-provenance verifier intent may be
upgraded to a bound supervisor tombstone only when the complete expected
terminal identity agrees. A timeout preserves both retry states; a schema-valid
authoritative newer terminal consumes finalizer state, while an unrelated or
malformed terminal fails closed.

The active intent directory contains only `intent.json` and `identity.json`.
Both are created mode 0600 through an exclusively created no-follow directory
descriptor, file-fsynced, directory-fsynced, and bound to the revalidated
parent identity. The gate state document records the exact sidecar identity;
the sidecar records the exact intent `(device,inode,bytes,sha256)`,
failure-payload digest, schema version, and run/verifier/mutation identity,
and binds back to the stable gate *lock* inode. This cross-binding is
revalidated in every fresh process, so replacing either file—even with
identical bytes—fails closed. Because both files are mode 0600 inside a mode
0700 directory owned by the same uid as the terminal, the binding proves
durable self-consistency, not authorship: an actor that can rewrite the whole
directory consistently can already replace the terminal directly, and gains
nothing beyond a failure tombstone. Parent-fsync failure removes or
quarantines only entries exclusively created by that attempt and leaves no
active authoritative pair.

A crash between `mkdir` and the pending gate transition leaves an idle gate
beside an intent directory. The idle gate is durable proof that no intent
reached its commit point, so a strict create prefix—neither entry, or just one
of them—is provable garbage: it is collected through the anchored directory
descriptor, unlinking only the two known mode-0600 single-link names, and the
loader reports no intent. A complete, fully cross-bound directory is instead a
durable decision, so its interrupted commit is finished rather than dropped. A
complete directory that does not cross-bind is neither: it fails closed and is
left untouched. Refused failure publications log the exact refusal reason, so a
lane that cannot publish never presents as merely "the finalizer did not
replace the receipt".

A held terminal lock does not suppress failure invalidation: the publisher
durably creates the pair under the intent gate, releases that gate, then may
time out trying the ordered gate→terminal CAS while the pending state continues
to block readers. Successful failure/PASS publication consumes both files by
a durable `consuming` gate state, an atomic intent-directory rename, parent
fsync, exact-identity cleanup, and a durable idle gate state. The `consuming`
state is durable *before* the rename, so a renamed directory can never sit
behind an idle gate. The rename alone never authorizes deletion. After the
terminal replacement and parent fsync, the gate atomically persists a
`committed_cleanup` phase containing the published terminal's complete
identity, the prior expected identity, both original entry names and complete
identities, the consumed-directory inode, payload digest, and provenance
context. Only then may cleanup
delete `intent.json`, fsync the child directory, delete `identity.json`, fsync
again, remove the consumed directory, fsync the parent, and finally persist an
idle gate. This fixed order makes an identity-missing/intent-surviving prefix
explicitly unreachable and unsafe.

Every fresh reader or publisher can idempotently finish the legal crash
prefixes: both files, sidecar only, empty consumed directory, or consumed
directory already absent. Each survivor is descriptor-read immediately before
unlink and must retain its device/inode/bytes/SHA-256 plus canonical
cross-binding. Missing entries are accepted only from `committed_cleanup`.
Equal-length tampering, an incompatible replacement terminal, or a foreign
entry fails closed without deletion. Cleanup proceeds across a changed
terminal only when its schema-valid provenance satisfies the explicit
newer-wins relation. The terminal publication lock is
opened by basename through the already anchored parent descriptor, with
no-follow, regular-file, single-link, mode and inode validation; a parent
namespace replacement cannot redirect lock creation and is detected when the
gate releases. Terminal, intent directory/files, intent gate lock, intent gate
state document, and publication lock remain
normalized-path/symlink/inode/hardlink-disjoint from the bundle, canonical
schemas, and complete recursive input closure.

The version-3 schema mirrors the state machine branches. An unavailable-
provenance failure must carry the exact three-key `failure_context` and cannot
carry run/mutation identity. A bound supervisor/finalizer failure must carry
`run_id` and `mutation_head_sha` and cannot carry `failure_context`. A
qualifying version-3 PASS explicitly rejects `outcome`, `failure`,
`failure_context`, and `provenance_state`; historical version-2 receipts remain
schema-readable but nonqualifying.

Example invocation (paths contain no credential):

```
uv run python scripts/node27_timeseries_compression_live_evidence.py \
  --bundle-path /home/nwm/NWM/.nhms-issue1069-live/bundle.json \
  --output-path /home/nwm/NWM/.nhms-issue1069-live/terminal.json
```

`PASS_TASK_4_5` is emitted only after all gates pass. On any failure, keep both
compression units inactive, restore the autopipe timer's exact prior state,
and preserve artifacts. Compression is not a transactional batch: a chunk
already compressed after a partial/timeout/regression remains compressed and
the outcome remains failed/partial. Do not rerun enforce, auto-decompress,
claim rollback from the schema dump, or relabel the evidence. Any later
`decompress_chunk` recovery is a separate authorization bound to the exact
successful receipt list, followed by fresh catalog/size/result/query checks.

The 2026-07-15 bound-1 operation succeeded, but its first terminal attempt was
rejected because these provenance artifacts were incomplete. Its dry-run and
enforce receipts remain historical operational evidence; they do not satisfy
task 4.5 and must not be relabeled. Replaying the evidence requires separate
human authorization for the exact decompression/recompression mutation.

#### 4.0.2 Authorized exact-chunk evidence replay

The user granted that separate authorization on 2026-07-15 for exactly one
decompression and one bound-1 recompression of
`_timescaledb_internal._hyper_3_7_chunk`; it does not authorize retention,
work on the compute role, timer activation, another chunk, or an additional retry.

Before decompression, keep both compression units inactive and quiesce
autopipe as in step 4. Capture `recovery.preflight` before mutation: verify the
six-field identity and range above, `is_compressed=true`, a positive chunk-row
count, and at least 322122547200 free filesystem bytes. It must also repeat the
full normal safety preflight: clean worktree; node-27 primary/container/role
identity; mode-0600 env; installed write guards; quiescent autopipe, DB writers
and conflicting locks; inactive compression units; and exact four-unit state
plus bounded journal artifact refs. Invoke the manual procedure only for that
fully-qualified relation, capturing UTC start/finish, exit code and returned
relation in the distinct `recovery.receipt`. Immediately require
`is_compressed=false` and the exact same row count. A missing return relation,
nonzero exit, target/SHA drift, row-count change, or low space blocks the replay
before recompression.

Only after the recovery receipt is complete may the normal compression
preflight be captured. The enforced chronology is recovery preflight <=
decompression start <= decompression finish <= compression preflight. The
bundle authorization records `replay_decompression=true` and one decompression
invocation; `out_of_scope.decompress_run` truthfully records `true` and is
accepted only when both recovery artifacts pass. Run a fresh v2 dry-run, write
both distinct selector snapshots, and require both snapshots plus the v2
enforce receipt to reselect the same exact target. Then perform the sole
bound-1, 900-second recompression and complete the full benchmark/cleanup
contract above. Never overwrite the historical v1 receipts.

### 4.1 Write guard overview

The three ingest write paths —
`workers/output_parser/parser.py::upsert_river_timeseries`,
`workers/forcing_producer/store.py::replace_forcing_timeseries`, and
`packages/common/forcing_domain_handoff_apply.py::
_replace_forcing_station_timeseries` — each call the shared helper
`packages.common.timescale_write_guard.check_batch_targets_uncompressed`
BEFORE their identity-scoped DELETE. The guard runs one catalog lookup
against `timescaledb_information.chunks` bounded by
`SET LOCAL statement_timeout = '5s'`, checking whether any compressed chunk
overlaps the batch's `[min(valid_time), max(valid_time)]` window. On
overlap, the guard raises `CompressedChunkWriteError` naming the chunk and
this runbook's decompress anchor. On catalog error, it fails closed with
`CompressedChunkGuardError` — no silent permit.

The guard is intentionally scoped to `hydro.river_timeseries` and
`met.forcing_station_timeseries` only. (The retired rebuild drill wrote to an
isolated staging schema and never tripped the guard; it no longer exists —
see the retirement record at the top of this runbook.)

#### 4.1.1 Pre-compression checklist (run BEFORE compressing a window, `#1781`)

Compression is one-directional in practice: once a window is compressed, any
run whose products get regenerated into it is permanently unappliable until an
operator decompresses. In 2026-08 a manual tiering pass compressed
`met.forcing_station_timeseries` chunk `_hyper_1_52_chunk` (2026-08-06..08-13)
while that window was still inside the product-regeneration horizon; node-22
then regenerated 88 runs into it, and the ingest tick spent days rejecting
them. Draining afterwards was measured and rejected (met 250 MB → 11.9 GB plus
river 7.0 GB → 196 GB against 521 GB free), so the runs were terminal-stated
instead. **The cheap place to prevent that is here, before compressing.**

Bind the candidate chunk's own bounds first — every check below reuses them:

```sql
\set target_chunk '_timescaledb_internal._hyper_1_52_chunk'

-- No trailing semicolon: \gset must terminate the query itself, and it binds
-- one psql variable per output column (:range_start, :range_end).
SELECT hypertable_schema || '.' || hypertable_name AS target_table,
   range_start, range_end
FROM timescaledb_information.chunks
WHERE format('%I.%I', chunk_schema, chunk_name) = :'target_chunk'
\gset
```

- [ ] **No decline record already points into the window.** A hit means this
  window has ALREADY cost runs their recompute — compressing further inside
  it compounds a known loss rather than creating a new one:

  ```sql
  SELECT d.run_id, d.reason_code, d.declined_at,
         h.status, h.start_time, h.end_time
  FROM ops.ingest_recompute_decline d
  JOIN hydro.hydro_run h USING (run_id)
  WHERE h.start_time < :'range_end'::timestamptz
    AND h.end_time   > :'range_start'::timestamptz
  ORDER BY d.declined_at DESC;
  ```

  Expected before a clean compression: **0 rows.**

- [ ] **Recent ticks are not already blocked on this window.** Both surfaces,
  on node-27:

  ```bash
  grep -o '"declines_active": [0-9]*' /home/nwm/autopipe-logs/autopipe.log | tail -20
  grep -c 'HANDOFF_APPLY_COMPRESSED_CHUNK_BLOCKED' /home/nwm/autopipe-logs/autopipe.log
  grep -n '"stage": "forcing_handoff"' /home/nwm/autopipe-logs/autopipe.log | tail -20
  ```

  How the log is laid out since #3224: every tick writes one single-line JSON
  digest (it carries `"declines_active"`), and the full pretty-printed summary
  follows it only when the tick was not quiet (a run ingested, failed, skipped
  or declined; a basin seeded or failed; provenance imported, unavailable or
  failed; an active decline; the statistics guard did, deferred or failed
  anything). So the first grep sees every tick, the other two see exactly the
  ticks that have something to show. The wrapper rotates the log at
  `AUTOPIPE_LOG_MAX_BYTES` (default 64 MiB) and keeps `AUTOPIPE_LOG_KEEP`
  (default 5) older generations as `autopipe.log.1` (newest) … `.5`; to look
  further back, grep them oldest first so `tail` still ends at the newest:
  `grep -o '"declines_active": [0-9]*' $(ls -tr /home/nwm/autopipe-logs/autopipe.log*) | tail -20`.

  Expected: `declines_active` flat (a rising value means runs are being
  terminal-stated right now), and no recent `forcing_handoff` failure whose
  run overlaps the window.

- [ ] **The window is older than the product-regeneration horizon.** The compute role
  regenerates products for cycles well after their initial run, so a chunk
  whose `range_end` is still inside that horizon is a live target:

  ```sql
  SELECT :'target_table' AS hypertable, range_end, now() - range_end AS age
  FROM timescaledb_information.chunks
  WHERE format('%I.%I', chunk_schema, chunk_name) = :'target_chunk';
  ```

  ```bash
  # The horizon, measured rather than assumed: on node-27, the newest
  # product write anywhere in the object store. A chunk whose range_end is
  # younger than the oldest run still being regenerated is a live target.
  find /home/ghdc/nwm/object-store/runs -maxdepth 3 -name 'rivqdown*' \
    -printf '%TY-%Tm-%Td %TH:%TM %p\n' | sort -r | head -20
  ```

  Expected: `age` comfortably exceeds the newest regeneration seen for that
  window. If it does not, **do not compress this chunk yet** — pick an older
  one.

**Disposition when any check hits.** Exactly two acceptable answers, and
"compress anyway and see" is not one of them:

1. **Drain first** — decompress the overlapping chunk(s) per §4.3, replay the
   affected runs (`scripts/node27_autopipeline.py --force --only-cycle …`), let
   the tick reach `rc=0`, delete the now-stale rows from
   `ops.ingest_recompute_decline`, then compress. Budget the full decompressed
   size for BOTH `met` and `hydro` (the 2026-08 measurement above is the shape
   of that bill).
2. **Explicitly accept the terminal state** — compress knowing those runs keep
   their pre-compression data forever, and record the decision in the change /
   issue that authorized the compression. The decline table is the audit trail;
   an accepted loss must be readable there, not inferred from a quiet log.

### 4.2 Residual reingest window mismatch

The guard's semantic scope is the batch time window, not the identity's
full history. A batch whose `valid_time` range is fully outside compressed
chunks BUT whose identity-scoped DELETE (`WHERE forcing_version_id = %s`
or `WHERE run_id = %s AND river_network_version_id = %s AND variable = %s`)
would touch older compressed rows falls through to TimescaleDB's raw
`cannot update/delete rows from chunk … as it is compressed` error. This
is a documented residual — not a guard bug. The response is identical to
the guarded case: use the decompress procedure below on the specific
chunk(s) TimescaleDB names.

### 4.3 Decompress procedure

#### 4.3.1 Operator triage codes

The compressed-chunk write guard surfaces via eight caller-observable string
codes, arranged as four `_BLOCKED` / `_GUARD_FAILED` pairs. Both members of a
pair come from the same call site: the `_BLOCKED` code is stamped by the arm
that catches the `CompressedChunkWriteError` subclass and therefore means a
compressed chunk was really detected; the `_GUARD_FAILED` code is stamped by the
base-class arm that follows it and means the guard could not certify the batch
(catalog SELECT lost its own 5s statement timeout, partial batch window, or an
unregistered hypertable). The code alone is the verdict — no free-text reading
required. `#1781` split the apply pair; the
`compressed-chunk-guard-except-split` change did the same at the forcing
producer, the output parser and both CLIs.
`HANDOFF_APPLY_COMPRESSED_CHUNK_BLOCKED` additionally has a second sanctioned
disposition since `#1781` (see its row). Grep the DB / stderr / receipt surface
for these literals when triaging a reingest failure:

| Code (literal string) | Where produced | How to observe |
|---|---|---|
| `HANDOFF_APPLY_COMPRESSED_CHUNK_BLOCKED` | `packages/common/forcing_domain_handoff_apply.py::apply_forcing_domain_handoff` — attached as `unavailable_report.unavailable_reasons[].code` (from `REASON_APPLY_COMPRESSED_CHUNK_BLOCKED`) by the `except CompressedChunkWriteError` arm, i.e. **only** when a compressed chunk was actually detected. It never means the guard itself failed (`#1781` split that off — see the next row). | Persisted on the apply report (DB or API response) that the caller inspects. Also on the ingest tick: the run's summary entry goes `outcome="declined"` and a row lands in `ops.ingest_recompute_decline` (its `detail` column carries the guard message naming the chunk). |
| `HANDOFF_APPLY_COMPRESSED_CHUNK_GUARD_FAILED` | Same function, `except CompressedChunkGuardError` arm (base class, `REASON_APPLY_COMPRESSED_CHUNK_GUARD_FAILED`). Means the guard could not certify the batch: its catalog SELECT failed under the 5s `SET LOCAL statement_timeout` (DB contention), the caller passed a partial batch window, or the hypertable is not in `HYPERTABLES_GUARDED`. | Apply report reason code; on the ingest tick the run stays `outcome="failed"`, the tick stays `rc=1`, and **no** `ops.ingest_recompute_decline` row is written. |
| `OUTPUT_PARSE_COMPRESSED_CHUNK_BLOCKED` | `workers/output_parser/parser.py::OutputParser.parse_run` — stamped on `hydro.hydro_run.error_code` via `mark_run_failed` by the `CompressedChunkWriteError` (subclass) arm, i.e. **only** when a compressed chunk was actually detected; also the stderr prefix emitted by the same-class arms in `workers/output_parser/cli.py` (both `shud-output` and `parse` subcommands, click and argparse legs) when the guard escapes. | `hydro.hydro_run.error_code` column; parser CLI stderr line `OUTPUT_PARSE_COMPRESSED_CHUNK_BLOCKED: ...`. |
| `OUTPUT_PARSE_COMPRESSED_CHUNK_GUARD_FAILED` | Same parser and CLI sites, base-class arm. Means the guard could not certify the batch: its catalog SELECT failed under the 5s `SET LOCAL statement_timeout` (DB contention), the caller passed a partial batch window, or the hypertable is not in `HYPERTABLES_GUARDED`. No chunk is involved. | `hydro.hydro_run.error_code` column; parser CLI stderr line `OUTPUT_PARSE_COMPRESSED_CHUNK_GUARD_FAILED: ...`. |
| `FORCING_PRODUCE_COMPRESSED_CHUNK_BLOCKED` | `workers/forcing_producer/cli.py` stderr prefix (click and argparse legs) — emitted by the subclass arm when `ForcingProducer.produce()` re-raises a `CompressedChunkWriteError` un-wrapped. | Forcing producer CLI stderr line `FORCING_PRODUCE_COMPRESSED_CHUNK_BLOCKED: ...`. |
| `FORCING_PRODUCE_COMPRESSED_CHUNK_GUARD_FAILED` | Same CLI sites, base-class arm: the guard itself failed (timeout / partial window / unregistered hypertable). | Forcing producer CLI stderr line `FORCING_PRODUCE_COMPRESSED_CHUNK_GUARD_FAILED: ...`. |
| `FORCING_COMPRESSED_CHUNK_BLOCKED` | `workers/forcing_producer/producer.py::ForcingProducer._mark_failed` — stamped on `met.forecast_cycle.error_code` when the subclass arm fires. | `met.forecast_cycle.error_code` column (with `status = 'failed_forcing'`). |
| `FORCING_COMPRESSED_CHUNK_GUARD_FAILED` | Same producer site, base-class arm: the guard itself failed, so nothing was proven about any chunk. | `met.forecast_cycle.error_code` column (with `status = 'failed_forcing'`). |

For all four pairs the routing is exact: `_BLOCKED` → decompress procedure in
§4.3.2 below (identify chunk from the structured error message → run
`decompress_chunk(...)` → re-run ingest), `_GUARD_FAILED` → never decompress.
Route on the code, and do NOT paper over either family with a generic ingest
retry.

Every `_GUARD_FAILED` code is **retryable and is not a decline**: there is no
chunk to decompress, so the failing operation keeps failing until the underlying
condition clears, exactly as it should. Triage it as a database health / wiring
problem instead:

- read the failure detail — the apply reason's `detail` (the redacted underlying
  error), the `error_code` row's `error_message`, or the CLI stderr line. A
  `QueryCanceled` / statement timeout means the
  `timescaledb_information.chunks` lookup lost a 5s race, i.e. DB contention.
  Check the caller's own concurrency and any concurrent `compress_chunk` /
  `ANALYZE` work, then let the next attempt retry;
- a "partial batch range" or "unregistered hypertable" detail is a **caller
  bug**, not an operational condition — it does not self-heal and needs a code
  fix (`packages/common/timescale_write_guard.py::HYPERTABLES_GUARDED`);
- for `HANDOFF_APPLY_COMPRESSED_CHUNK_GUARD_FAILED` specifically: the ingest
  tick's run stays `outcome="failed"`, the tick stays `rc=1`, and **no**
  `ops.ingest_recompute_decline` row is written. If it persists across many
  ticks, do NOT convert it into a decline by hand (do not insert into
  `ops.ingest_recompute_decline`) — that would suppress a run whose products
  were never proven unappliable.

`HANDOFF_APPLY_COMPRESSED_CHUNK_BLOCKED` is the one code with a sanctioned
alternative (`#1781`): the ingest tick records the blocked recompute in
`ops.ingest_recompute_decline` and stops retrying it, which is the correct
disposition when the regenerated products are not worth the decompress bill
(§4.1.1 disposition 2). Decompressing is still the way to actually apply them.
Either way the decision is now explicit and queryable — what is NOT acceptable
is leaving the tick to rediscover the block every 10 minutes. To take the
decompress route on a run already declined, decompress the chunk and re-run
with `--force` (which bypasses the exclusion entirely), or delete the run's
rows from `ops.ingest_recompute_decline`; a decompress alone does not reopen
the decision, because nothing about the products changed. The same exit
applies on the parse side (`#2690`): a `published` run whose re-parse hits
`OUTPUT_PARSE_COMPRESSED_CHUNK_BLOCKED` is declined as `PUBLISHED_REPARSE_FAILED`
with that code leading `detail`; `OUTPUT_PARSE_COMPRESSED_CHUNK_GUARD_FAILED` is
never declined.

#### 4.3.2 Manual decompress steps

When a reingest surfaces `CompressedChunkWriteError` or TimescaleDB's raw
compressed-chunk error, follow this manual procedure. Do NOT introduce an
automated decompress-on-demand lane (ADR 0002 decision 3 — the manual
escape hatch is intentional; automated decompress-on-demand would
re-introduce write amplification the compression tier is meant to
prevent).

Decompress the `met` AND `hydro` chunks covering the window together: a partial
decompress (met decompressed, river still compressed) lets the forcing handoff
succeed and then trips the parse-stage guard in
`workers/output_parser/parser.py::PsycopgOutputParserRepository.upsert_river_timeseries`
(its `check_batch_targets_uncompressed` call) instead, which `#1781` deliberately does
NOT terminal-state — that failure stays a plain `rc=1` retry, so a half-drained
window trades one loop for another.

1. Identify the offending chunk from the error message. Example structured
   error:

   ```
   Reingest targets compressed chunk _timescaledb_internal._hyper_1_1_chunk
   in hydro.river_timeseries; run decompress procedure per
   docs/runbooks/tier-node27-timeseries-storage.md#43-decompress-procedure
   before retrying.
   ```

2. On node-27, connect to the active primary PG as a role authorized to
   decompress. Example:

   ```
   psql "postgres://nhms_owner@127.0.0.1:55432/nhms"
   ```

3. Confirm the chunk is currently compressed (belt-and-suspenders — the
   error already asserted this, but a manual re-run may already have
   decompressed it):

   ```
   SELECT chunk_schema, chunk_name, hypertable_schema, hypertable_name,
          is_compressed, range_start, range_end
   FROM timescaledb_information.chunks
   WHERE chunk_schema = '_timescaledb_internal'
     AND chunk_name = '_hyper_1_1_chunk';
   ```

3a. **Resolve the complete residency group and size the check against the
   right device.** Decompression restores data into the origin chunk's own
   tablespace, so the filesystem that needs room is that tablespace's device,
   not necessarily pgdata's. Live hot storage is `pg_default` → `df -h /home`.
   Historical `ghdc` residue, if still catalogued, is **not** the successor
   (Recorded exception 2026-08-06; ADR 0002 Amendment 2026-08-29). The future
   DB-only successor is `nhms_cold` on `/data/GHDC` after #1894. Compare
   against `before_compression_total_bytes` from
   `chunk_compression_stats(<hypertable>)`. Capacity preflight is
   `required_cold = before_compression_total_bytes + operator cold reserve`
   and `required_hot = operator WAL reserve`; retained compressed source
   bytes stay allocated until commit and are not treated as free. #1893
   owns production reserve values.

   A compressed chunk has two identities: the origin shell and the internal
   compressed relation. At a **terminal** boundary, moving only the origin
   shell does **not** prove compressed bytes left `/home`. The #1892 isolated
   2.10.2 probe froze one accepted sequence,
   `shell_first_decompress_recompress_atomic`:

   ```
   BEGIN;
   -- Probe fixture timeouts were 2s/30s on tens of KiB. Production
   -- lock/statement/wall budgets are owned by #1893 and must be sized
   -- for a full uncompressed rewrite plus WAL, not copied from the probe.
   SET LOCAL lock_timeout = '<production budget>';
   SET LOCAL statement_timeout = '<production budget>';
   -- LOCK TABLE origin, compressed heaps IN ACCESS EXCLUSIVE MODE (OID order)
   -- ALTER TABLE origin SET TABLESPACE nhms_cold
   -- ALTER INDEX every origin index SET TABLESPACE nhms_cold (quote %I)
   -- SELECT decompress_chunk(origin); prove expanded origin/index/TOAST cold
   -- SELECT compress_chunk(origin); prove new complete group cold + parity
   COMMIT;
   -- fresh connection readback
   ```

   Do **not** ALTER the compressed heap or TOAST. Do **not**
   `attach_tablespace` to either business hypertable. Rejected alternatives
   (`move_chunk`, direct compressed-heap ALTER, decompress-first hot
   expansion, two-transaction) are evidence, not fallback lanes. The
   transaction is a full cold-device rewrite; budget cold expansion plus hot
   PGDATA/WAL while the original compressed source remains until commit.

   TimescaleDB index names can begin with a digit
   (`10_23_river_timeseries_pkey`), which is not a valid bare identifier. A
   PGDATA-only backup is incomplete once any `pg_tblspc` target exists. Root
   `mdadm --detail` plus both-member SMART PASS is required before production
   re-admission of `/dev/md0`; `[UU]` is insufficient. #1894 owns those gates.

4. Decompress the chunk:

   ```
   SELECT decompress_chunk('_timescaledb_internal._hyper_1_1_chunk'::regclass);
   ```

   `decompress_chunk` returns the fully-qualified chunk relation on
   success. If it errors with "chunk … is not compressed", the chunk was
   already decompressed by a prior manual step; move on.

5. Re-run the ingest / reingest that failed. The guard's next lookup on the
   same chunk range will now find `is_compressed = false` and permit the
   DELETE + INSERT.

6. After the reingest succeeds, plan a re-compression pass. The scheduled
   compression runner (`nhms-node27-timeseries-compression.timer`, cadence
   documented in `#851`) will pick the chunk up on its next tick provided
   the chunk's `range_end` is older than the configured lag. If the chunk
   is inside the lag window (i.e. still "warm"), let it age; do not force
   an out-of-cadence compression.

   **Before restarting that timer, check what else it will compress.** The
   runner is not a native TimescaleDB policy — `timescaledb_information.jobs`
   carries no compression job; it is the systemd timer, gated by
   `NODE27_TIMESERIES_COMPRESSION_LAG_SECONDS` (live `172800` = 2 days since
   the 2026-08-07 short-lag decision, §4.3.2.1; the committed template still
   ships `604800` = 7 days — read the box, not the template) and bounded to
   `NODE27_TIMESERIES_COMPRESSION_PER_TICK_BOUND` chunks per tick.
   Every chunk whose `range_end` is older than the lag is a candidate, not
   just the one you decompressed. Because the write guard refuses **any**
   write overlapping a compressed chunk's range — including pure inserts of
   new rows (`packages/common/timescale_write_guard.py`, half-open overlap on
   the incoming batch's `[valid_time_min, valid_time_max]`) — compressing a
   chunk that a pending backlog still needs to write into blocks that backlog
   wholesale. If a catch-up ingest is outstanding (e.g. after a scheduler
   outage), keep the compression timer stopped until the catch-up has
   advanced past those chunk ranges.

   After a shell-first migration, recompression of a cold origin creates a
   new compressed sibling that inherits `nhms_cold` on 2.10.2. Resolve the
   complete group (origin, new compressed relation, every index, owned TOAST)
   and treat any remaining hot member as mixed/recovery, never success. The
   same accepted sequence, targeting `pg_default`, is the inverse move-back.
   Never treat origin-shell movement as byte movement. Never "restore" a cold
   group by deleting a referenced tablespace path. Historical `ghdc` is not
   the destination for new moves. WAL evidence from the isolated probe is
   instance-level `pg_wal_lsn_diff` from `0/0`, not a per-group byte count.
   An injected missing-relation SQL error is not proof that a selected
   relation disappeared.

Rollback: none required — `decompress_chunk` is idempotent and can be
undone by the scheduled compression runner. If the reingest itself
completes but the operator wants to abandon the decompress state, force a
compression pass with the runner's enforce flag once the chunk falls
outside the lag window.

#### 4.3.2.1 Short-lag regime (2026-08-07, md0 outage): outage recovery MUST decompress first

自 2026-08-07 起生产 lag 从 604800（7 d）降为 **172800（2 d）**（
`infra/env/node27-timeseries-compression.env`，备份
`*.bak-lag7d-20260807`）：md0 故障后大 chunk 无处安放，/home 独自承载
稳态未压缩量，必须把峰值从 ~800 G（本周 + 7 d 缓冲周）压到 ~515 G
（本周 + 2 d 缓冲周）。md0 恢复、DB 大 chunk 重新有独立设备后可回调。

短 lag 的运维铁律：**任何超过 lag 时长（2 d）的 ingest 中断，恢复追赶
之前必须先对受影响的"已关闭周" chunk 执行上文的手工 decompress 流程**
——补算的旧 cycle 会往已压缩周写替换窗口 DELETE + INSERT，直接追会撞
写保护 guard（或在支持 DML 的版本上触发严重膨胀）。判定受影响范围：
补算最早 cycle 的预报时段起点落进哪些周，哪些周就要先解压。解压需要
预留膨胀空间（历史实测 ~400 G/周,先 `df -h /home`），追平后由
compression timer 按 lag 自动重新压缩。

计算角色的对偶约束（2026-09-22；#3225 调整 lag）：调度器回填深度 `NHMS_SCHEDULER_LOOKBACK_HOURS +
NHMS_SCHEDULER_CYCLE_LAG_HOURS` 必须 ≤ 本 lag（48 h），生产取 32 + 10 = 42 h，留 6 h 余量（lag 取
16 h 时二者之和恰等于 48 h），保证常态下回填（含新流域冷启动追赶）不会写进已压缩 chunk。
超过 48 h 的中断恢复，除本节的先解压外，还须临时调大计算角色调度器的 lookback 覆盖中断跨度（否则
中断前的 cycle 在窗外、下一个 cycle 永久等待前驱），追平后改回 32。见
`production-ops/service-bringup.md` §3.1.1。

#### 4.3.3 Recreating the `nhms-db` container (mount-critical)

The node-27 primary PostgreSQL runs in a container named `nhms-db` created
with a plain `docker run` — **there is no compose file and no systemd unit for
it anywhere in this repo**. `infra/docker-compose.dev.yml` defines a service
that is also named `nhms-db`, but that is the *local dev* stack (named volume,
port 5432, dev credentials); using it as a recreate template on node-27
produces a database that cannot open production data. Do not.

Since 2026-08-06 the container has been mount-critical for the **historical
`ghdc` residue**: if that catalog name still exists, all three bind mounts
below must be present or PostgreSQL cannot open those leftover relations.
That is a residue constraint, not authorization to recreate `ghdc`.
The former #1891 successor bind (`nhms_cold`) is withdrawn; neither #1894's
historical installer nor this recreation recipe authorizes adding it.

**2026-11-05:** the cluster was rebuilt by fresh initdb on `/home` after the 14T
`/dev/md0` was retired (see "Current PGDATA location" at the top). There is no
`ghdc` catalog entry any more; the third bind is an empty stub kept only so the
container spec stays identical. The binds to carry over are now:

| Host | Container |
|---|---|
| `/home/nwm/nhms-primary/pgdata` | `/home/postgres/pgdata/data` |
| `/home/nwm/nhms-evidence` | `/var/lib/postgresql/evidence` |
| `/home/nwm/nhms-tablespace-ghdc-stub` | `/home/postgres/pgdata/tablespaces/ghdc` |

Never point a bind at `/data/GHDC/...`: that path is now a plain directory on
the root LV, and an empty PGDATA bind there would start an empty cluster.

Never type the DB password: carry the environment over from the running
container into a `0600` file and delete it once `docker run` has read it.

**Never re-resolve the floating `pg15-latest` tag from a registry.**
`packages/common/node27_external_contract_snapshot.json` pins two compared
fields: `host_context.nhms_db_image_id` (a `sha256:` image id — TimescaleDB
2.10.2 / PostgreSQL 15.2) and `host_context.nhms_db_image_ref` (the literal
tag string `timescale/timescaledb-ha:pg15-latest`, measured from
`.Config.Image`, i.e. from whatever argument `docker run` was given).
`scripts/node27_external_contract_snapshot.py` compares both
(`COMPARED_SECTIONS` includes `host_context`), exiting `3` on drift — which
§4.4 classifies as stop-and-full-PR-loop, not a patch bump.

That double pin constrains the recreate in both directions:

- `docker pull` before recreating (or a cold cache resolving the tag anew)
  can move `nhms_db_image_id` — a newer `pg15-latest` ships a TimescaleDB
  library that may not carry `2.10.2`, and the extension fails to load
  against the on-disk catalog, on the production primary, mid-window.
- Passing the digest itself to `docker run` moves `nhms_db_image_ref`
  (`.Config.Image` would become the `sha256:` string instead of the tag) —
  a guaranteed exit-3 that §4.4 then tells you to treat as a full-loop stop.

The procedure below threads both: **verify the local tag still resolves to
the pinned image id, then run the tag.** Both compared fields stay unchanged
and `--check` can genuinely return 0. Fall back to the digest only when the
tag is gone/cold — and then expect and record the benign `_ref`-only drift.

1. Quiesce writers — stop `nhms-node27-autopipe.timer` and any in-flight
   `node27_autopipeline.py`, and wait for `/tmp/autopipe.cron.lock` to free.
   Also stop the other node-27 timers for the duration
   (`nhms-node27-timeseries-compression`, `-timeseries-retention`,
   `-resource-governance`); they will otherwise fire against a stopped DB and
   litter failure receipts.

2. Capture the full prior spec, stop, and **rename rather than remove** the
   old container so it stays available as a rollback:

   Run steps 2-4 in one `tmux`/`screen` session — `$TS`, `$ENVFILE`, `$IMAGE`
   and `$IMAGE_DIGEST` are shell variables and do not survive a dropped ssh
   session. If you must reconnect, re-derive `TS` from the file names before
   continuing.

   ```bash
   TS=$(date -u +%Y%m%dT%H%M%SZ)
   ENVFILE=/home/nwm/.nhms-db.env.$TS
   umask 077
   docker inspect nhms-db --format '{{range .Config.Env}}{{println .}}{{end}}' \
     | grep -v '^$' > "$ENVFILE"
   # HostConfig + a credential-free Config subset, to diff against after
   # recreate (step 4). Do NOT save the full inspect: its .Config.Env carries
   # the DB password and would outlive the 0600-and-delete discipline this
   # section mandates. Healthcheck/Cmd/Entrypoint/Labels live in .Config, not
   # .HostConfig, so both captures are needed for real coverage.
   docker inspect nhms-db | jq -S '.[0].HostConfig' \
     > /home/nwm/nhms-db-hostconfig-$TS.json
   docker inspect nhms-db | jq -S 'del(.[0].Config.Env) | .[0].Config' \
     > /home/nwm/nhms-db-config-$TS.json
   # Pin the engine. RepoDigests is an IMAGE field — querying it on the
   # container is a template error (verified on node-27 2026-08-06), so
   # resolve the image id first, then ask the image for its digest.
   IMAGE=$(docker inspect nhms-db --format '{{.Image}}')
   IMAGE_DIGEST=$(docker image inspect "$IMAGE" \
     --format '{{if .RepoDigests}}{{index .RepoDigests 0}}{{end}}')
   echo "pinned: $IMAGE / ${IMAGE_DIGEST:-<no registry digest>}"
   # Assert the local tag still resolves to the pinned image id. This is what
   # lets step 3 run the tag (keeping .Config.Image == the pinned
   # nhms_db_image_ref) without risking a silently newer engine.
   TAG_ID=$(docker image inspect timescale/timescaledb-ha:pg15-latest \
     --format '{{.Id}}' 2>/dev/null)
   [ "$TAG_ID" = "$IMAGE" ] \
     && echo "tag OK: pg15-latest -> $TAG_ID" \
     || echo "TAG MISMATCH OR ABSENT: use the \$IMAGE / \$IMAGE_DIGEST branch in step 3"
   # If IMAGE_DIGEST is empty the image was never pulled by digest — the
   # cold-cache fallback in step 3 does not exist. Keep the old container
   # until a pull of the pinned digest is proven from this host.
   # -t 300: a multi-hundred-GB instance can exceed docker's 10s default and
   # get SIGKILLed into crash recovery.
   docker stop -t 300 nhms-db
   docker logs --tail 20 nhms-db   # expect "database system is shut down"
   docker rename nhms-db nhms-db-pretbs-$TS
   ```

   Measured on node-27 (2026-08-06): `IMAGE` resolves to the exact digest the
   contract fixture pins (`sha256:ad39c4fb…`), `.Config.Image` is
   `timescale/timescaledb-ha:pg15-latest` (matching the pinned
   `nhms_db_image_ref`), and the registry digest is
   `timescale/timescaledb-ha@sha256:a8e3322e…` (non-empty, so the fallback is
   real on this host).

3. Recreate with the full mount set, from the pinned image. The required flag
   set is owned by
   [`node-27-database-container-operations.md` §4](node-27-database-container-operations.md#4-容器重建);
   this command matches it flag for flag, and on any conflict that section wins
   (#3060). `-p 127.0.0.1:55432:5432` keeps PostgreSQL off the public NICs,
   `--shm-size=1g` replaces Docker's 64M `/dev/shm`, and
   `--stop-signal=SIGINT` plus `--stop-timeout=300` give a clean fast shutdown
   instead of a SIGKILL into crash recovery:

   ```bash
   docker run -d \
     --name nhms-db \
     --restart unless-stopped \
     --user 1005:1005 \
     --env-file "$ENVFILE" \
     -p 127.0.0.1:55432:5432 \
     --shm-size=1g \
     --stop-signal=SIGINT \
     --stop-timeout=300 \
     -v /home/nwm/nhms-primary/pgdata:/home/postgres/pgdata/data \
     -v /home/nwm/nhms-evidence:/var/lib/postgresql/evidence \
     -v /home/nwm/nhms-tablespace-ghdc-stub:/home/postgres/pgdata/tablespaces/ghdc \
     timescale/timescaledb-ha:pg15-latest postgres
   rm -f "$ENVFILE"
   ```

   Running the *tag* is deliberate — but only because the assert above proved
   it still resolves to `$IMAGE`. It keeps `.Config.Image` equal to the pinned
   `nhms_db_image_ref`, so a clean recreate leaves **both** compared fields
   untouched and `--check` can genuinely return 0. Two failure branches:

   - Assert fails (tag now resolves elsewhere, e.g. someone pulled): run
     `"$IMAGE"` instead, accept that `--check` will report an
     `nhms_db_image_ref`-only drift, and record it as procedure-induced —
     `nhms_db_image_id` must still match; if *it* differs, stop, §4.4.
   - Cold cache (tag absent entirely): run `"$IMAGE_DIGEST"` — it is
     pullable, whereas the bare image id would turn the cache miss into a
     hard `docker run` failure mid-window. Same `_ref`-only drift applies.
     If step 2 recorded `<no registry digest>`, this branch does not exist;
     restore the renamed container instead.

   A fallback `_ref` drift is **permanent** (`.Config.Image` is fixed at
   container creation), so every later `--check` — including §4.0's
   pre-mutation gate — exits 3 until it is closed. Never leave it standing:
   a check operators learn to look past for one key is a check that does
   nothing. Close it, after step 4 has fully passed, by either
   - **returning to green locally** (preferred, registry-free on the assert
     branch): `docker tag "$IMAGE" timescale/timescaledb-ha:pg15-latest`
     (cold-cache branch: `docker pull "$IMAGE_DIGEST"` first), then repeat
     steps 2-4 once more running the tag — both compared fields match
     again; or
   - **re-baselining via §4.4**: a full-loop PR updating
     `nhms_db_image_ref` in the fixture, with the `--dump` attached.

   `--user 1005:1005` is the host `nwm` uid/gid and must match the ownership
   of all three host paths; the tablespace directory is `nwm:nwm` mode `0700`.

4. Verify before declaring success. Two distinct environments are needed:
   `node27-ingest.env` supplies `DATABASE_URL` for the psql checks in (a);
   the contract check in (b) needs the §4.4 canonical setup instead — repo
   cwd, the *replay* env (PG connection vars, not just a DSN), and
   `XDG_RUNTIME_DIR` for the `systemctl --user` probes. Mixing them up makes
   (b) fail with a probe error (exit 5), not a verdict.

   ```bash
   # (a) The mount is present AND actually serving data. `ls -ld` and
   #     pg_tablespace_location() both succeed even when the third -v is
   #     missing — docker silently creates an empty bind source and
   #     pg_tablespace_location() just reads the pg_tblspc symlink. Only a
   #     real read of a ghdc-resident chunk proves the mount. LIMIT 1 —
   #     it opens the relation files without scanning the multi-hundred-GB
   #     chunk on a cold cache.
   set -a; . /home/nwm/NWM/infra/env/node27-ingest.env; set +a
   docker exec nhms-db ls -ld /home/postgres/pgdata/tablespaces/ghdc
   psql "$DATABASE_URL" -c \
     "SELECT 1 FROM _timescaledb_internal._hyper_3_10_chunk LIMIT 1"
   psql "$DATABASE_URL" -c \
     "SELECT spcname, pg_tablespace_location(oid) FROM pg_tablespace ORDER BY 1"

   # (b) The engine did not drift — §4.4 canonical invocation, verbatim.
   cd /home/nwm/NWM
   set -a; . infra/env/node27-timeseries-compression-replay.env; set +a
   export XDG_RUNTIME_DIR=/run/user/$(id -u)
   uv run python scripts/node27_external_contract_snapshot.py --check; echo "exit=$?"

   # (c) Nothing else in the container spec was silently dropped.
   #     HostConfig covers shm-size/ulimits/network/log-opts; the Config
   #     subset covers healthcheck/cmd/entrypoint/labels/user.
   diff <(jq -S . /home/nwm/nhms-db-hostconfig-$TS.json) \
        <(docker inspect nhms-db | jq -S '.[0].HostConfig')
   diff <(jq -S . /home/nwm/nhms-db-config-$TS.json) \
        <(docker inspect nhms-db | jq -S 'del(.[0].Config.Env) | .[0].Config')

   # (d) Display is live.
   curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8080/healthz

   # (e) The container-operations §4 acceptance: /dev/shm is 1.0G and the
   #     port is published on loopback only.
   docker exec -i nhms-db df -h /dev/shm
   docker inspect nhms-db --format '{{json .HostConfig.PortBindings}}'
   ```

   Expect (before 2026-11-05): one row (`?column? = 1`) from the
   `ghdc`-resident chunk — a `could not open file` error here means the mount
   is wrong; `ghdc` at `/home/postgres/pgdata/tablespaces/ghdc`. Since the
   2026-11-05 fresh initdb there is no `ghdc` tablespace or
   `_hyper_3_10_chunk`: skip the chunk read, and expect the `pg_tablespace`
   query to list only `pg_default` and `pg_global`. Then: `--check` exit `0` on the
   tag path (on the `$IMAGE`/`$IMAGE_DIGEST` branches an
   `nhms_db_image_ref`-only drift is the expected, recorded outcome — any
   other drifted key: stop, §4.4); the `HostConfig` diff empty (before
   2026-11-05: only the intended third mount); `200` from the display API;
   `/dev/shm` at `1.0G` and every `HostIp` equal to `127.0.0.1`. Then restart the
   timers stopped in step 1, and delete
   `/home/nwm/nhms-db-hostconfig-$TS.json` (it is spec-only, no credentials,
   but there is no reason to accumulate them).

Rollback: `docker stop nhms-db && docker rm nhms-db && docker rename
nhms-db-pretbs-$TS nhms-db && docker start nhms-db`. Valid only while no chunk
has been moved to `ghdc`; once data lives there the old container cannot serve
it, and recovery means restoring the mount, not the container.

### 4.4 host-contract snapshot 漂移处置 (`#1089`)

`packages/common/node27_container_contract.py` pins three MEASURED node-27 host
contracts — `CONTAINER_PG_RESTORE_REALPATH`, `SYSTEMD_UNSET_TIMESTAMP`,
`CLIENT_BACKEND_TYPE`. CI cannot observe the host they were measured on, so a
systemd / docker / PostgreSQL / TimescaleDB upgrade (or a moved `pg_wrapper`
symlink) drifts them silently and the drift surfaces first inside an authorized
mutation window as a G-class misjudgment. `scripts/node27_external_contract_snapshot.py`
re-measures them live, READ-ONLY, and diffs against the committed baseline
`packages/common/node27_external_contract_snapshot.json`.

Read-only by construction: the only argvs it can spawn are `systemctl --user
show`, `systemctl --version`, `docker --version`, `docker inspect`,
`docker exec nhms-db /usr/bin/readlink -f ...`, `docker exec nhms-db
/usr/bin/pg_restore --version`, and `psql -c` with SELECT/SHOW-only SQL from a
frozen tuple. `--check` never writes a file; `--dump` writes only stdout or an
explicit `--output`. There is no auto-update path.

**Invocation (out-of-band, any time, no mutation window needed):**

```bash
ssh -p 32099 nwm@210.77.77.27
cd /home/nwm/NWM && git status --porcelain && git pull --ff-only
set -a; . infra/env/node27-timeseries-compression-replay.env; set +a   # PG env, never embedded in the repo
echo "XDG_RUNTIME_DIR=${XDG_RUNTIME_DIR:-<unset>}"                    # must be /run/user/$(id -u)
export XDG_RUNTIME_DIR=/run/user/$(id -u)                             # if unset
uv run python scripts/node27_external_contract_snapshot.py --check; echo "exit=$?"
```

`systemctl --user` locates the user manager through `$XDG_RUNTIME_DIR`; with it
unset the probe exits non-zero with "Failed to connect to bus"
(`scripts/node27_timeseries_compression_supervisor.py:187-194`) and the check
reports a probe-execution failure — that is a broken probe, not a verdict about
the host. Fix the environment and rerun.

|exit|meaning|action|
|---|---|---|
|0|no drift, fixture aligned with the contract module|continue|
|2|usage/input error (bad CLI, missing or malformed fixture)|fix the invocation; not a host verdict|
|4|MISALIGNMENT: fixture `contract` section ≠ `node27_container_contract` constants (decided BEFORE any probe runs, so nothing was measured). The same exit also fires when the contract module cannot be IMPORTED at all — the section is then unverifiable, which fails closed identically|read the report line: a constant-vs-fixture mismatch is a repo-side bug (fix in a PR, never on the node); an import failure is an on-node environment fix — run from the repo root or `PYTHONPATH=/home/nwm/NWM uv run python scripts/node27_external_contract_snapshot.py --check` and rerun, no PR needed|
|3|DRIFT: a compared value moved; the report names `section.key`, expected and observed|stop; run the loop below|
|5|PROBE-EXECUTION FAILURE: a probe could not run, exited non-zero, exited 0 empty, or exited 0 without the property it measures. A zero-exit EMPTY result lands here too (e.g. the `timescaledb` extension row disappearing returns nothing, not a changed value), so a genuine host change can present as a probe failure|the probe is usually broken (env, daemon, container down). Never treated as drift; repair and rerun — but check the probe the report NAMES against the host first, before concluding "probe bug"|

**Drift handling loop (never a silent fixture update):**

1. Capture the `--check` report and a fresh `--dump` verbatim (`uv run python
   scripts/node27_external_contract_snapshot.py --dump --output
   ~/node27-contract-snapshot-$(date -u +%Y%m%dT%H%M%SZ).json`). Both are PR
   evidence.
2. Decide, in PR review, one of exactly two outcomes:
   - **accept the new contract** — update the fixture, the
     `node27_container_contract.py` constants, and the hermetic-lock
     mutation-RED tests bound to them TOGETHER in one PR (the alignment guard
     in `tests/test_node27_external_contract_snapshot.py` reds if any of them
     moves alone), or
   - **roll back the host change** — revert the upgrade / restore the image and
     rerun `--check` until it exits 0.
3. Never commit a fixture update alone to make the check green. A `contract.*`
   drift means a value that supervisor/verifier predicates are bound to has
   moved; the consumers must be re-reviewed in the same PR.

**The patch-version-only drift class.** Ubuntu unattended security upgrades bump
`host_context.docker_version` / `host_context.systemd_version` patch strings
without touching any pinned behaviour. Handling: confirm no semantic change —
the `contract` section values are unchanged, the drift report names ONLY
`host_context.*` version strings, and the version moved by a patch component —
then update the fixture via PR with the `--dump` attached. This exception is
deliberately narrow: any drift naming `contract.*`, `nhms_db_image_id`,
`nhms_db_image_ref` or a MAJOR/MINOR version component is NOT a patch bump and
goes through the full loop above. Do not let "it's just a version bump" become
the default answer — a check operators mindlessly re-baseline is a check that
does nothing (the G9 lesson inverted).

**Limitation (do not over-read a green check).** The unset-timestamp contract is
witnessed through a reserved never-existing unit
(`nhms-external-contract-snapshot-witness-does-not-exist.service`), because the
real recurring compression unit has run this boot (daily 04:25 UTC timer) and so
renders a real timestamp. That witnesses systemd's *rendering* contract only —
it says nothing about the live state of the recurring unit at any checkpoint, so
a green `--check` still does NOT imply the mutation-window checkpoints pass.
What the fixture's `informational.recurring_unit` counter-evidence (the real
unit's live ActiveState/SubState/ExecMainStartTimestamp) used to expose was a
consumer defect: both planes gated the window on a whole-dict equality that
pinned the never-started rendering, so the first checkpoint after any timer tick
aborted. **Resolved in `#1255`**: the gate is now the four-field
current-activity/identity predicate `recurring_unit_idle_divergences`
(`packages/common/node27_container_contract.py`), bound by
`scripts/node27_timeseries_compression_supervisor.py` and
`scripts/node27_timeseries_compression_live_evidence.py`. `InvocationID` and
both `ExecMainStartTimestamp*` fields stay captured in the checkpoint show
document as evidence (key set and types pinned verifier-side) and no longer
gate — so an inactive/dead unit that ticked earlier this boot, exactly what
`informational.recurring_unit` records, is now an admitted checkpoint.

**Scheduling is operator-gated.** #1089 installs no timer and no GitHub Actions
workflow. Until an operator schedules one (a weekly `--check` on the node is the
intended shape), §4.0 step 3 is the sole pre-mutation interception point.
`informational` (measured_at, hostname, backend_type distribution, the real
recurring unit's state) is dump-recorded and NEVER compared, so a scheduled
check cannot flake on autovacuum or parallel-worker noise.

### 4.5 大 chunk 追赶（timeout 墙 override，`#1156`）

Normal compression and bounded catch-up use **one compression env** and a
single compression launch leg. There is no cold env requirement, no
`--cold-env` preflight, and no paired cold wrapper/service wall. Statement
timeout plus 300 s cleanup must fit the wrapper; the wrapper plus the
existing strict systemd margin (`> wrapper + 40 s`) must fit the service.
Defaults are wrapper `3900` s and committed service `3941` s (`3900 + 40 +
1`). Template `3941` is the repository unit declaration; it does not claim
the currently observed live `TimeoutStartUSec` has changed. Retention stays
scheduled at 06:36 UTC; this section does not retighten that cadence.

A terminal chunk that outgrows the per-chunk statement timeout cannot pass the
automated lane. Selection is table-major and newest `range_end` first within a
table (#2425), then `[:per_tick_bound]`, so such a chunk is re-selected every
tick (and burns it) only while it is among the first `per_tick_bound` of that
order — at bound 1, while it is the newest eligible chunk of the first table
with eligible chunks. Once at least `per_tick_bound` newer chunks of that
table are eligible it moves to `deferred` and stops blocking. A bound-1 catch-up selects the newest
eligible chunk of the first table with eligible chunks, so step 4a's dry-run
check that the selection is the intended chunk stays the gate: if it shows
another chunk, stop. A catch-up is a
bounded one-file override window, not a manual `statement_timeout = 0` DDL.

**The defaults already cover the steady state — check before you override.**
`#1352` resized the compression statement/wrapper pair to `3600000` ms /
`3900` s. The compression-only oneshot wall is `3941` s against measured
node-27 numbers: compressing `hydro.river_timeseries` chunk
`_hyper_3_32_chunk` (268 GB) took 1607 s on 2026-08-10, i.e. **~6.0 s/GB**, and
`chunk_compression_stats` puts steady-state weekly chunks of that hypertable at
268–409 GB (1600–2450 s). The 60-minute default therefore covers ~600 GB, about
1.5× the largest chunk observed to date, and the 2026-07-25/26 incident chunk
(333 GB, roughly 20 minutes) would pass unaided today. Override only for a
chunk that measures beyond that envelope — first estimate it as
`pg_total_relation_size / 1 GB × 6 s` and compare against the 3600 s ceiling.

**Runner wall ≠ supervisor wall.** This section tunes the *recurring runner*
lane: `NODE27_TIMESERIES_COMPRESSION_WRAPPER_WALL_SECONDS`, resolved by the
compression preflight and passed to its pinned `/usr/bin/timeout` launch, plus
`nhms-node27-timeseries-compression.service`'s `TimeoutStartSec`. The
`--wall-seconds 900` on `nhms-node27-timeseries-compression-replay.service` and
the supervisor's own hard wall (§4.0.1) are a *different* lane with a different
knob; nothing here changes them, and they do not follow this env file.

**The compression-only declarations** (the env file mode 0600):

|file and variable|catch-up value|rule|receipt echo (schema 2.1+)|
|---|---|---|---|
|compression env: `NODE27_TIMESERIES_COMPRESSION_COMPRESS_TIMEOUT_MS`|measured chunk duration × ~1.5, in ms (for example `5400000`)|minimum 1000; above `3600000` requires bound `1`|`budget.compress_timeout_ms`|
|compression env: `NODE27_TIMESERIES_COMPRESSION_WRAPPER_WALL_SECONDS`|at least `ceil(timeout_ms/1000)+300` (for example `5700`)|actual compression wrapper; defaults to `3900`|`budget.wrapper_wall_seconds`|
|compression env: `NODE27_TIMESERIES_COMPRESSION_PER_TICK_BOUND`|`1`|mandatory when the compression timeout is raised|`per_tick_bound`|
|compression env: `NODE27_TIMESERIES_COMPRESSION_SYSTEMD_WALL_SECONDS`|strictly above wrapper + `40` (for example `5741` for `5700 + 40 + 1`)|must match the already-installed larger drop-in|`budget.systemd_wall_seconds`|

The compression preflight rejects a malformed, duplicate, unsafe or
insufficient env before the DB runner launches. It reads the one file as an
inert descriptor-bound map, builds the child environment from that exact read,
and emits no secret values. The thin wrapper never sources the env; the Python
runner cross-checks the exported assembly values. Absent cold env and absent
cold pair keys succeed. Removed `--cold-env` / `--launch cold` flags refuse.

**Every tick's receipt records the configuration that tick resolved** (issue
`#1351`, receipt `schema_version` `"2.1"`): the `budget` object plus
`per_tick_bound` are the record of the four values above, so a catch-up tick
and a default tick are distinguishable after the fact — read them, do not
reconstruct them from the env file, which may already have been rolled back.
Read each field for what it is worth:

- `budget.compress_timeout_ms` and `per_tick_bound` were **applied** by that
  tick — the timeout as the per-chunk `SET statement_timeout`, the bound as the
  selection cap.
- `budget.wrapper_wall_seconds` is **parsed and invariant-checked** by the
  Python runner and is also the exact value the preflight passes to its
  pinned `timeout` process from the same inert env-file read; the receipt shows
  what the runner received through that assembled child environment.
- `budget.systemd_wall_seconds` is a **declaration echo** — the process cannot
  read the unit file (`scripts/node27_timeseries_compression.py:111-116`), so
  the receipt only proves what the env file declared. Check 2 below
  (`systemctl --user show -p TimeoutStartUSec`) is the only step that queries
  the user unit manager for the installed wall (scope fixed per issue `#1387`).
  That query is an operator check of the drop-in just installed; it is not a
  claim that production's currently observed timeout has already moved.

The only receipt without a `budget` block is the config tombstone
(`outcome: "failed"`, `failure.stage: "config"`), written when the
configuration was refused and no budget was ever in force.

**Why `+300` is the enforced cleanup contract.** A catch-up tick pays for the
display-watermark resolution, two 10-second `git` lineage probes, catalog
enumeration, size measurements before and after compression, reconciliation,
receipt publication and process cleanup. The non-compress budget can reach
roughly 300 seconds under lock contention. Therefore the resolver requires
`ceil(COMPRESS_TIMEOUT_MS/1000) + 300` or more. The service wall must then be
strictly larger than that wrapper plus 40 seconds.

**Mandatory ordering.** The preflight validates declarations; it cannot inspect
systemd's actual `TimeoutStartSec`. The steps therefore prevent a larger env
from reaching a smaller real service wall.

1. **Stop and mask the timer first** for the full window, and keep replay or
   supervisor lanes out of it:

   ```bash
   systemctl --user stop nhms-node27-timeseries-compression.timer
   systemctl --user mask nhms-node27-timeseries-compression.timer
   systemctl --user stop nhms-node27-timeseries-compression.service
   ```

2. **Install the matching larger systemd drop-in before changing the env.**
   Choose a service wall strictly greater than wrapper plus 40; for a
   `5400000` ms compression timeout and wrapper `5700`, use `5741` seconds.

   ```bash
   DROPIN_DIR="$HOME/.config/systemd/user/nhms-node27-timeseries-compression.service.d"
   DROPIN_BACKUP="$HOME/node27-timeseries-compression-override.pre-catchup"
   test ! -e "$DROPIN_BACKUP" || {
     printf '%s\n' "existing catch-up drop-in backup: $DROPIN_BACKUP" >&2
     exit 1
   }
   mkdir -p "$DROPIN_DIR"
   if test -e "$DROPIN_DIR/override.conf"; then
     cp -p "$DROPIN_DIR/override.conf" "$DROPIN_BACKUP"
   fi
   printf '[Service]\nTimeoutStartSec=5741\n' > "$DROPIN_DIR/override.conf"
   systemctl --user daemon-reload
   systemctl --user show -p TimeoutStartUSec nhms-node27-timeseries-compression.service
   ```

   Verify the displayed wall before any env edit. The committed default is
   `TimeoutStartSec=3941`; no process introspects this setting. This is a
   user-scope unit: do not use a system-scope drop-in or `systemctl` without
   `--user`. Template `3941` is not proof that the live unit already matches.

3. **Snapshot the compression env file, then edit it.** Keep mode 0600 and
   ownership, and never print the DSN. Do not provision or require a cold env.

   ```bash
   cp -p /home/nwm/NWM/infra/env/node27-timeseries-compression.env \
     ~/node27-compression-env.pre-catchup
   ```

   Set compression timeout `5400000`, compression wrapper `5700`, compression
   bound `1`, and `NODE27_TIMESERIES_COMPRESSION_SYSTEMD_WALL_SECONDS=5741`.
   Run the compression preflight before the dry run:

   ```bash
   /home/nwm/NWM/.venv/bin/python /home/nwm/NWM/scripts/node27_timeseries_budget_preflight.py \
     --compression-env /home/nwm/NWM/infra/env/node27-timeseries-compression.env --check
   ```

4. **Dry-run, then enforce, then clean up — in that order.** Run 4a and 4b
   inside a `tmux`/`screen` session (same convention as §4.3.3): the enforcing
   tick can run ~30 minutes, and an ssh hangup on a bare foreground invocation
   kills the process group mid-DDL and leaves you with no terminal output —
   only whatever receipt was already flushed.

   ```bash
   # a. dry-run tick: confirm the selection set is the intended chunk
   /home/nwm/NWM/scripts/node27_timeseries_compression_once.sh \
     --receipt-path /home/nwm/node27-compression-catchup-dryrun.json
   # b. the single enforcing tick, distinct receipt path. The lifecycle lock
   #    remains only an overlap backstop; it does not replace the stopped/masked
   #    timer or the ordered service-wall change above.
   /home/nwm/NWM/scripts/node27_timeseries_compression_once.sh --enforce \
     --receipt-path /home/nwm/node27-compression-catchup-enforce.json
   ```

   Cleanup is fail-safe: stop the service if it remains active, restore the
   compression env declaration while it cannot run, run the compression
   preflight on the restored file, then remove or restore the drop-in and
   reload. Only after `TimeoutStartUSec` verifies the default `3941`-second
   wall may the timer be unmasked and started. There must be no interval in
   which the service can launch with an env wrapper wall larger than the
   installed systemd wall.

   ```bash
   DROPIN_DIR="$HOME/.config/systemd/user/nhms-node27-timeseries-compression.service.d"
   DROPIN_BACKUP="$HOME/node27-timeseries-compression-override.pre-catchup"
   systemctl --user stop nhms-node27-timeseries-compression.service || true
   cp -p ~/node27-compression-env.pre-catchup \
     /home/nwm/NWM/infra/env/node27-timeseries-compression.env
   /home/nwm/NWM/.venv/bin/python /home/nwm/NWM/scripts/node27_timeseries_budget_preflight.py \
     --compression-env /home/nwm/NWM/infra/env/node27-timeseries-compression.env --check
   if test -e "$DROPIN_BACKUP"; then
     cp -p "$DROPIN_BACKUP" "$DROPIN_DIR/override.conf"
   else
     rm -f "$DROPIN_DIR/override.conf"
   fi
   systemctl --user daemon-reload
   systemctl --user show -p TimeoutStartUSec nhms-node27-timeseries-compression.service
   systemctl --user unmask nhms-node27-timeseries-compression.timer
   systemctl --user start nhms-node27-timeseries-compression.timer
   CLEANUP_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ); printf '%s\n' "$CLEANUP_AT"
   ```

   Do not remove the larger drop-in or unmask the timer while the larger env
   declaration remains. The catch-up is unfinished while any override residue
   exists. A wall longer than the normal timer window must be run manually
   outside that window; retention remains scheduled at 06:36 UTC.

   Both checks read the *intended* configuration. The third check reads what a
   real tick **resolved**: after the first default timer tick following the
   cleanup, confirm its receipt carries the default budget triple and bound
   (issue #1351). Unlike the two checks above it cannot be satisfied by an env
   file that no running tick has picked up yet — but read it for what it
   proves: the runner-side effective `compress_timeout_ms` and
   `per_tick_bound` were actually applied by that tick, while
   `systemd_wall_seconds` is only the declaration that tick read. **Check 2 is
   the only step that queries the unit manager for the installed wall**; check
   3 does not replace it. All §4.5 unit-manager commands — the drop-in
   install, the timer `stop`/`mask`, and check 2 — target the *user* manager
   (`systemctl --user`), matching this tier's user-scope install. The
   historical system-scope variants of these commands (fixed per issue
   `#1387`) succeeded silently against the system manager while the user
   timer kept firing — the dangerous half was `stop`/`mask`, which reported
   success while stopping nothing.

   Check 3 must establish *freshness before budget*, in that order. §4.5's own
   window stopped and masked the timer, and both catch-up ticks wrote
   per-invocation `--receipt-path` files, so the default path still holds the
   **pre-window** receipt until a post-cleanup tick overwrites it in place. Nor
   does absence rescue you: a wall-`TERM`ed first post-cleanup tick (the exact
   shape env residue produces) writes no receipt at all and leaves the old
   clean one sitting there. Asserting the budget against that stale file is a
   false pass.

   The freshness anchor is `CLEANUP_AT` — the UTC instant you recorded when
   cleanup completed — **not** the timer's LAST column. §4 "Per-tick capacity"
   compares `generated_at` against the last trigger from
   `systemctl --user list-timers`; that predicate answers a different question
   and is unsound here, because this window masked the timer and `Persistent=true`
   catches up only on a *missed elapse*, which a same-day window produces none
   of. After the unmask the LAST column therefore still reports the
   **pre-window** 04:25 trigger, and the untouched pre-window receipt
   (`generated_at` 04:25:30 ≥ trigger 04:25:00, default budget) would pass
   every branch with zero post-cleanup ticks having run. `generated_at >=
   CLEANUP_AT` subsumes that comparison — cleanup necessarily completes after
   the last pre-window trigger — so the `list-timers` read stays only as a
   diagnostic: it tells you when the next tick is due.

   ```bash
   # 1. diagnostic only — when is the next default tick due? (NOT the anchor)
   systemctl --user list-timers nhms-node27-timeseries-compression.timer

   # 2. the default-path receipt must be POST-CLEANUP and carry the defaults
   # CLEANUP_AT must be the value you recorded at cleanup completion above;
   # unset (e.g. a fresh shell) aborts here rather than defaulting to anything.
   : "${CLEANUP_AT:?not set — record it at cleanup completion (see the cleanup block above) before running check 3}"
   /home/nwm/NWM/.venv/bin/python - "$CLEANUP_AT" <<'PY'
   import json, sys
   from datetime import datetime

   cleanup_at = datetime.fromisoformat(sys.argv[1].replace("Z", "+00:00"))
   receipt = json.load(open("/home/nwm/NWM/artifacts/receipts/node27_timeseries_compression.json"))
   version = receipt.get("schema_version")
   print(version, receipt.get("generated_at"), receipt.get("outcome"),
         receipt.get("budget"), receipt.get("per_tick_bound"))

   # (1) is there a post-#1351 receipt here at all? Not a budget verdict.
   # Every version that carries `budget` counts — "2.1" (#1351) onwards;
   # an ordered lower bound survives any future bump that has nothing to do
   # with budgets, without needing an edit here.
   assert tuple(map(int, version.split("."))) >= (2, 1), (
       f"no post-#1351 default tick at this path yet (schema_version={version})"
   )

   # (2) freshness — only a receipt written after cleanup completed says
   #     anything about the cleanup.
   generated_at = datetime.fromisoformat(receipt["generated_at"].replace("Z", "+00:00"))
   assert generated_at >= cleanup_at, (
       "receipt predates cleanup — no post-cleanup default tick has run yet; "
       "wait for the next 04:25 UTC tick"   # NOT a pass
   )

   # (3) only now does the budget describe the current configuration.
   budget = receipt.get("budget")
   assert budget is not None, (
       "config tombstone (failure.stage=config): the configuration was REFUSED "
       "and no budget was ever in force — the env file is still broken"
   )
   assert budget == {
       "compress_timeout_ms": 3600000,
       "wrapper_wall_seconds": 3900,
       "systemd_wall_seconds": 3941,
   }, "catch-up budget still in force"
   assert receipt.get("per_tick_bound") == 4, "catch-up budget still in force"
   PY
   ```

   Steps (1) and (2) fail with their own diagnosis on purpose: a `2.0` receipt
   or one whose `generated_at` predates `CLEANUP_AT` is "no post-cleanup tick
   has run yet", **not** "the budget is wrong" and **not** a pass. Re-run the check after the next 04:25 UTC tick;
   if the unit went `failed` instead, that is §4's `rc=124` wall path, not a
   budget question.

   Only delete `~/node27-compression-env.pre-catchup` after the `diff` is
   clean. A `git status`-clean worktree is *not* one of these three checks — the
   env file is gitignored (`.gitignore:18 infra/env/*`), so `git status` can
   never see env residue; it is still worth a glance for the different failure
   of someone having edited the committed unit file instead of installing the
   drop-in.

A manual silent-window `SET statement_timeout = 0; SELECT compress_chunk(...)`
is the **last resort**, not the procedure: it produces no receipt, no
provenance and no bounded lock, and it is what this section exists to avoid.

**What a wall leaves behind, and how to clear it.** Whichever of the three
walls trips — the `statement_timeout` on the DDL, the real systemd
`TimeoutStartSec` taking `TERM` mid-DDL, or the preflight's pinned
`/usr/bin/timeout` — the tick exits nonzero, and
because `nhms-node27-timeseries-compression.service` is `Type=oneshot` with no
`Restart=`, the unit is left `failed/failed` with `MainPID=0`. It stays that way
until the next timer tick overwrites the state, or until an operator runs
`systemctl --user reset-failed nhms-node27-timeseries-compression.service`. That
is a *residue*, not a running job: the mutation-window checkpoint gate (the
replay supervisor of §4.0.2 and the §4.0.1 live-evidence twin, which bind one
shared predicate) refuses such a window with a dedicated message that says the
unit is failed from an earlier tick, not running, and names that `reset-failed`
as the remedy. This does **not** conflict
with the "do not `reset-failed` to manufacture a clean state" rule in §4.0
step 4: that rule guards the ADJACENT `nhms-node27-autopipe.service` during the
gated first-enforce evidence capture, where the failed state is itself the
evidence being preserved — a different unit in a different phase.

**Scope vs §4.0 step 9.** The blanket "do not call `compress_chunk` manually"
in the gated first-enforce protocol (§4.0 step 9) belongs to that one-shot
forensic evidence run. This section governs incident catch-up on a lane that is
already live. The two do not overlap and neither relaxes the other.

### 4.6 River identity normalization: backfill + cutover (`#1339`) — historical, never executed

Archive status:
- status: superseded
- current_authority: db/migrations/000059_river_timeseries_narrow_expand.sql; db/migrations/000060_river_timeseries_contract.sql
- superseded_by: docs/adr/0002-node27-timeseries-hot-cold-tiering.md, section "Amendment (2026-09-19)"
- status_since: 2026-09-19
- archive_scope: section
- retained_for: the 2.10.2 engine measurements and the #1339/#1476 fail-closed taxonomy, which are still the record of why the narrow store has the shape it has; applies to §4.6 through the paragraph before §4.7

**This whole section is dead procedure. Do not execute any of it.** The
identity switch it describes — an in-place cutover of the text-identity
`hydro.river_timeseries` via `hydro.verify_river_identity_normalization()` and
`hydro.cutover_river_identity_normalization()` — was written but **never ran**.
No migration ever called either function; `000060_river_timeseries_contract.sql`
dropped both (`:100-101`) on node-27 on 2026-09-19 alongside the table they
would have operated on. The runner `scripts/node27_river_identity_backfill.py`
that §4.6.2 drives was deleted by `timeseries-narrow-store-expand-contract`
task 6.3 (`bd06c6dd`) and is no longer in the tree.

What shipped instead is expand–contract, recorded in §4.10 (itself now history —
its window has executed):
`000059_river_timeseries_narrow_expand.sql` renamed the old table to
`hydro.river_timeseries_legacy` and created a new key-only, one-day
`hydro.river_timeseries` beside it; `000060` dropped the legacy table, both
functions and `hydro.hydro_run.timeseries_store`. Window receipt:
[`receipts/2026-09-19-i9-contract-window/README.md`](../../openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-09-19-i9-contract-window/README.md).
Glossary: "legacy store" and "routing column" in `openspec/glossary.md`.

Read on only for the engine facts: the 2.10.2 DDL refusals under
`timescaledb.compress = true`, the measured `VALIDATE`/`SET NOT NULL` costs, and
the fail-closed backfill taxonomy are real measurements and they are why the
delivered design creates a new table rather than mutating one.

Migration `000050_river_identity_normalization.sql` adds integer surrogate keys
to the four authority tables, three native enums, and seven **nullable** columns
on `hydro.river_timeseries`. It backfills nothing and switches nothing. This
section is the operating procedure for the two things that follow: filling
those columns (routine, repeatable, online) and switching the primary key +
compression settings onto them (a one-shot maintenance window).

All timings below are measured, not estimated — node-27 throwaway database
`nhms_1339_probe`, 2026-08-15, PG 15.2 / TimescaleDB 2.10.2. Full log:
`openspec/changes/river-identity-normalization-backfill/probe-1339-throwaway.md`.

#### 4.6.1 Applying migration 000050 (low peak)

Adding `INTEGER GENERATED ALWAYS AS IDENTITY` cannot use the fast-default path,
so each authority table is fully rewritten under `ACCESS EXCLUSIVE`:

| Table | Rows | Measured | Notes |
|---|---|---|---|
| `core.river_segment` | 209,126 | **~10 s** (extrapolated from 6.6 s at 228 MB) | 355 MB, 7 indexes; on the MVT read path |
| `hydro.hydro_run` | 3,609 | 61 ms | |
| `core.basin_version` | 20 | 46 ms | |
| `core.river_network_version` | 20 | 47 ms | |

The migration sets `lock_timeout = '2s'` before each `ALTER`. That bounds the
**wait** for the lock, not the rewrite: if a long-running reader holds the
table, the statement fails with `canceling statement due to lock timeout`
instead of queueing in front of every subsequent reader. On that failure,
re-run — every block is idempotent (a re-applied `ADD COLUMN IF NOT EXISTS
... IDENTITY` is a 0.563 ms no-op, measured). Apply at low peak.

#### 4.6.2 Backfill (routine, online)

> **Retired env names (#3146).** `scripts/node27_river_identity_backfill.py` no longer exists, so
> nothing reads the `NODE27_RIVER_IDENTITY_BACKFILL_*` keys below (`..._RECEIPT_PATH`, `..._LOCK_PATH`,
> `..._BATCH_PAGES`, `..._LOCK_TIMEOUT_MS`, `..._DURATION_WALL_MS`). They are kept as history; do not set them.

```bash
# Dry-run FIRST, always. Reports per-chunk rows/bytes/pending counts, the batch
# plan, estimated bloat against /home headroom, and the compressed/active skip
# lists. Mutates nothing.
NODE27_RIVER_IDENTITY_BACKFILL_RECEIPT_PATH=/home/nwm/receipts/river-identity-$(date -u +%Y%m%dT%H%M%SZ).json \
NODE27_RIVER_IDENTITY_BACKFILL_LOCK_PATH=/home/nwm/locks/river-identity-backfill.lock \
  uv run python scripts/node27_river_identity_backfill.py

# Optional: one REAL batch, timed, with pg_locks observation, then rolled back.
  uv run python scripts/node27_river_identity_backfill.py --probe

# Enforce. See the mandatory preconditions below.
  uv run python scripts/node27_river_identity_backfill.py --enforce
```

**Mask the compression timer for the whole enforce window.** This is not
advisory. The timer fires daily at 04:25 UTC with `PER_TICK_BOUND=3` (`=4`
when #1339 ran, `=2` from 2026-09-18 to 2026-11-26); a tick
landing mid-backfill compresses a chunk that still holds NULL rows, and the
only way to reach those rows again is decompressing 200+ GB.

```bash
systemctl --user mask --now nhms-node27-timeseries-compression.timer
# ... backfill ...
systemctl --user unmask nhms-node27-timeseries-compression.timer
systemctl --user start nhms-node27-timeseries-compression.timer
```

The runner records the timer's `is-active` / `is-enabled` in every receipt, so
"was the timer masked?" is answerable after the fact rather than from memory.

**Disk headroom precheck.** A full-row `UPDATE` writes a new tuple version for
every row: the heap roughly doubles, and the indexes churn with it, until
`VACUUM` reclaims the dead versions. The runner reports
`disk.estimated_bloat_bytes` against `disk.avail_bytes` on `/home`. Recompute
at execution time — `/home` was 576 G free on 2026-08-15 and that number moves.

**`VACUUM` each chunk as it completes.** Not optional either. Post-#1338 the
display read shape depends on a `river_timeseries_pkey` Index Only Scan
(000049:20); a full-row rewrite clears the visibility map's all-visible bits and
those scans fall back to heap fetches until the map is rebuilt.

```bash
docker exec nhms-db psql -U nhms -d nhms -c 'VACUUM (ANALYZE) _timescaledb_internal._hyper_3_NN_chunk;'
```

Watch display read latency across the backfill as a regression observation
point.

**Chunks the runner will not touch, and what to do about them.**

- *Compressed* — TimescaleDB 2.10 permits no DML against compressed storage.
  Orchestration is decompress → backfill → recompress, reusing the existing
  runners; this runner deliberately embeds no decompression (single
  responsibility, and decompression is already receipted elsewhere):
  1. decompress the chunk via the decompression-replay procedure (§4.3),
  2. re-run the backfill (the chunk is now eligible),
  3. `VACUUM` it,
  4. recompress via `scripts/node27_timeseries_compression.py --enforce`.
- *Active* — the chunk ingest is currently writing. Backfilling it would
  contend for row locks and never converge, because ingest keeps producing new
  NULL rows. It is picked up automatically on a later round once it becomes
  terminal. The only override is `--final-sweep`, which is a cutover
  precondition, not routine operation — and it refuses unless it first observes
  the chunk's write counters frozen across an observation window.

**Fail-closed stops.** A `stopped` receipt is not a completed run. Five causes,
distinguished in `stop.stage`:

- `shortfall` — the batch found more sentinel candidates than it could update.
  `stop.unmatched_rows` counts rows no authority row resolves (referential rot);
  `stop.unmappable_rows` counts text values outside the enums. Both are data
  decisions: escalate, do not widen the enum or invent an authority row to make
  the runner proceed. **First check the double-zero case:** when
  `stop.unmatched_rows == 0` *and* `stop.unmappable_rows == 0` (the reason text
  says so explicitly), this is almost certainly not rot. The candidate count and
  the UPDATE are two READ COMMITTED snapshots of one transaction, so a DELETE
  that commits between them — or any concurrent write that moves rows out of the
  block range; the output parser's re-parse delete window on a terminal chunk is
  the routine channel — inflates the shortfall while leaving
  both diagnostics at zero, because they run after the UPDATE. Check that
  re-parse window first; if it explains the gap, simply re-run the backfill (the
  batch was rolled back and the cursor rewound, so it is retried intact). Only a
  non-zero diagnostic count is a data-corruption escalation.
- `duration_wall` — a batch exceeded the wall even after one halved-range retry.
  Lower `NODE27_RIVER_IDENTITY_BACKFILL_BATCH_PAGES` or raise
  `..._DURATION_WALL_MS`; do not loop the runner against a struggling database.
- `lock_contention` — the batch UPDATE failed with SQLSTATE `55P03`
  (lock_not_available) or `40P01` (deadlock_detected); the SQLSTATE is in
  `stop.reason`. This is an overlap problem, not a batch-size problem: pause the
  ingest writer, wait out the idle window, then rerun. A plain `--enforce` run
  only ever reaches *terminal* chunks, so on the routine path that pause (plus
  waiting out the output parser's re-parse window on that chunk) is the whole
  remedy — `--final-sweep` is **not** a terminal-chunk remedy; its quiescence
  gate covers the *active* chunk only, and the flag stays what it is elsewhere
  in this runbook, a cutover precondition. Do **not** lower
  `..._BATCH_PAGES` or raise `..._DURATION_WALL_MS` — halving a range shortens
  the scan, not the lock wait — and the runner deliberately does not retry.
  `--probe` does not classify at all: a lock failure under `--probe` surfaces as
  `failure.stage: "runner"` (with the exception class name on stderr), not as a
  `stop.stage` receipt.
  Coverage (#1476, adopted): each batch sets `SET LOCAL lock_timeout` beside its
  `SET LOCAL statement_timeout`, from
  `NODE27_RIVER_IDENTITY_BACKFILL_LOCK_TIMEOUT_MS` (default 5000 ms, echoed in
  the receipt as `bounds.lock_timeout_ms`). A pure lock *wait* therefore ends at
  `55P03` and reaches this stage, instead of running out the statement timeout
  and being reported as `duration_wall`; deadlocks (`40P01`) reach it as before.
  The bound must stay strictly below `..._DURATION_WALL_MS` — the runner refuses
  the configuration before any batch otherwise, because at or above the wall the
  statement timeout fires first and every contention event is mislabelled again.
  Setting it to `0` is refused too: PostgreSQL reads `lock_timeout = 0` as "wait
  forever".
- `ingest_not_quiescent` — `--final-sweep` was asked to touch the active chunk
  while its write counters were still moving. Nothing was written. Complete the
  ingest pause (step 1 of the cutover sequence in 4.6.3), confirm it, and rerun;
  do not drop the flag to make the refusal go away, because that just leaves the
  active chunk unfilled and the cutover's `VALIDATE` will fail on it later.
- `compressed_chunk_guard` — the shared write guard refused a batch. Read
  `stop.reason` to tell the two cases apart: a **compressed chunk** (the
  compression timer fired mid-run — mask the timer, then run the
  decompress → backfill → recompress procedure above for that chunk) versus a
  **guard lookup failure or a chunk missing from the catalog** (infrastructure:
  the chunk was dropped or renamed, or the catalog query failed — investigate
  before rerunning; the guard refuses to certify what it cannot see). Batches
  committed before the refusal are kept, counted, and resumable — the receipt's
  `cursor` points at the batch that was refused.

#### 4.6.3 Cutover (one-shot maintenance window) — dead procedure, never executed

**Unrunnable as of 2026-09-19.** Step 3's
`hydro.verify_river_identity_normalization()` and step 5's
`hydro.cutover_river_identity_normalization()` were dropped by
`000060_river_timeseries_contract.sql:100-101`; both calls now raise
`function does not exist`. The table the sequence operates on was dropped in the
same statement. This is not an annotation problem — the sequence has no valid
execution path and is retained only as the record of the design that
expand–contract replaced (§4.10; receipt
[`receipts/2026-09-19-i9-contract-window/README.md`](../../openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-09-19-i9-contract-window/README.md)).
The measured costs below are still true of TimescaleDB 2.10.2.

There is **no work that can be done ahead of the window.** With
`timescaledb.compress = true` in force, TimescaleDB 2.10.2 rejects
`ADD CONSTRAINT ... CHECK`, `VALIDATE CONSTRAINT`, `SET NOT NULL`,
`CREATE UNIQUE INDEX` and `DROP CONSTRAINT` alike — measured with **zero**
compressed chunks present, so it is the setting and not the data that blocks
them. Disabling the setting requires the whole hypertable decompressed. The
usual escape hatches are all closed too: `ADD CONSTRAINT ... PRIMARY KEY USING
INDEX` is unsupported on hypertables, `CREATE INDEX CONCURRENTLY` is rejected,
and `WITH (timescaledb.transaction_per_chunk)` is incompatible with `UNIQUE`.

Ordered sequence — do not reorder:

1. **Pause ingest.**
2. **`--final-sweep`** to fill the last chunk. It asserts write quiescence
   first and refuses if anything is still writing.
3. **`verify`** — read-only, no locks, run it before committing to the window:

   ```sql
   SELECT * FROM hydro.verify_river_identity_normalization();
   ```

   All ten counts must be zero except `rows_total`. A non-zero
   `equality_audit_divergent` means the ingest writer's `ON CONFLICT DO UPDATE`
   branch refreshed text columns after the surrogate columns were filled; fix it
   with a re-sweep, do not proceed. **This is a human gate** — the cutover
   function does not re-run these counts (that would be a second full scan, and
   the in-transaction `VALIDATE` already guarantees zero NULLs).
4. **Decompress every chunk** via the decompression-replay runner. Budget the
   space: the two compressed chunks alone were 268 GB and 215 GB before
   compression. **Recompute headroom at execution time**, and add two more
   consumers on top: the new integer primary-key index, and the sort space its
   build needs. Compressed chunks accumulate over time, so this requirement
   only grows — this is an argument for doing it sooner rather than later.
5. **Cutover**, one transaction:

   ```sql
   SELECT hydro.cutover_river_identity_normalization();
   ```

   It refuses if any chunk is still compressed. Inside, in order: disable
   compression → drop the text foreign key → seven `CHECK ... NOT VALID` +
   `VALIDATE` + `SET NOT NULL` → drop the old primary key → add the integer
   primary key → re-enable compression with the integer segmentby/orderby.
   Calling it twice is a no-op, not an error.
6. **Recompress** via `scripts/node27_timeseries_compression.py --enforce`, then
   unmask the timer.

**Cost shape inside the window.** `VALIDATE CONSTRAINT` measured ~0.5 s per
column per 3M rows, so budget on the order of ten minutes for seven columns at
460M rows. `SET NOT NULL` is then scan-free (0.59–0.79 ms measured, against
1161 ms without the validated check). The dominant cost is the primary-key index
build, which happens inside the window and holds `ACCESS EXCLUSIVE` — **display
reads are blocked for its duration**. The measured base rate is 2.969 s for
3.024M rows; at 460M this is superlinear (sort and `maintenance_work_mem`
bound), so **re-measure on a larger toy before scheduling the window** rather
than extrapolating linearly from that figure.

**Abort / rollback.** If the transaction fails at any point — most likely at
`VALIDATE` if a NULL slipped through — everything reverts. The table is left
exactly as it was before the call: `compress = true`, zero compressed chunks,
old primary key and text foreign key intact, no leftover check constraints.
That rollback fidelity is pinned by the node-27 throwaway integration test
(`tests/test_river_identity_normalization_integration.py`, negative path:
catalog snapshot before == after), not by the probe log — the probe ran
statement-by-statement in autocommit and never exercised an abort. Recovery is
simply to recompress with the compression runner. There is no half-cut-over
state and no compensating action to write.

**Precondition checklist before opening the window:**

- [ ] Write-path `ON CONFLICT` target adapted to the new primary key (this is
      the follow-up issue's work — the cutover changes the conflict target, and
      `workers/output_parser/parser.py` still names the text columns).
- [ ] Display **read** path switched to the integer keys, or a covering index
      on the text columns built to replace the dropped primary key. 000049
      measured that the old text primary key is the *only* index serving the
      MVT and stats-probe shapes ("no Seq Scan fallback"), and
      `services/tiles/mvt.py`, `apps/api/routes/hydro_display.py` and
      `packages/common/forecast_store.py` still filter on the text columns.
      Cutting over without this turns every display query into a sequential
      scan of a 249 GB table. Belongs to the same follow-up switch issue as the
      write-path item above.
- [ ] Ingest paused and confirmed quiescent.
- [ ] `verify` returns zeros.
- [ ] Disk headroom recomputed for full decompression + index build + sort.
- [ ] Compression timer masked.
- [ ] Low-peak window, display-read blocking announced.

**The foreign-key loss never happened.** This paragraph used to record, as an
accepted cost, that the cutover would leave the fact table with no
database-enforced referential link to `core.river_segment`. The cutover never
ran, so the loss was never taken. The engine fact behind it is real —
TimescaleDB 2.10.2 requires foreign-key columns to be covered by segmentby, and
the cutover's target segmentby was integer-only, so
`river_timeseries_river_segment_id_river_network_version_id_fkey` could not have
survived it (measured:
`ERROR: column "river_segment_id" must be used for segmenting`).

The delivered narrow table sidesteps the rule instead of paying it: `000059`
creates it key-only with both foreign keys inline (`:13`, `:16`) and a segmentby
list (`run_key, river_segment_key`, `:62`) that **is** the foreign-key column
set. Measured live on node-27 after `000060`, both are present and enforced:
`river_timeseries_run_key_fkey` → `hydro.hydro_run(run_key)` and
`river_timeseries_river_segment_key_fkey` → `core.river_segment(river_segment_key)`.
`basin_version_key` and `river_network_version_key` carry no FK. Current
authority: ADR 0002 "Amendment (2026-09-19)" and `pg_constraint` itself.

### 4.7 ingest 前沿 chunk 统计漂移 (`#1378`)

生产 display 的 `GET /api/v1/layers/discharge/valid-times`（named-identity 分支）
在 node-27 上从 0.56 ms 退化到 887 ms。索引全在场且 `indisvalid=t`，查询形状没变——
病灶是**前沿 chunk 的 planner 统计**。

#### 成因：新值不可见

每个新 cycle 写入的 `run_id`/`run_key` 是该 chunk 统计里**不存在的值**。planner 对
未见过的值估行 ≈ 0，于是在 `DISTINCT … ORDER BY valid_time DESC LIMIT` 下判定
"顺 `valid_time` 索引逐行过滤很快就能凑够 LIMIT"，翻转掉 identity 键索引；实际前沿
之外全是别的 run 的行，执行器一路扫（实测 `Rows Removed by Filter: 2,715,324`）。

关键是**翻转由新 cycle 的第一批行触发，与修改行数体量无关**。整条 ingest 链
（`scripts/node27_autopipeline.py`、`workers/output_parser`、
`scripts/node27_timeseries_compression.py`）原本一个 ANALYZE 都没有，统计新鲜度
完全押在 autovacuum 的 10% scale factor 上——250M 行的 chunk 允许 ~25M 行修改才触发
autoanalyze，而 2026-08-20 复采时 chunk 58/62 各挂 ~6.8M `n_mod_since_analyze`
（2.7%/5.5%），远不到线。所以**不能用体量阈值治**：任何高阈值都会在每次刷新后留下
一段"新 cycle 已进、统计未见"的必然复发窗口。

#### 看护：一处显式 ANALYZE

| 位置 | 触发 | 目标 | 上限 / 超时 |
|---|---|---|---|
| autopipe tick phase 3.5（publish 之后、summary 之前） | 本 tick **实际 ingest ≥ 1 个 run**（`already_ingested` 不算——那种 tick 没写行） | 两张 hypertable 的**未压缩** chunk 中 `n_mod_since_analyze >= 10_000` 者 | 每 tick 至多 3 个（按 `n_mod` 降序），逐条 `statement_timeout = 120 s`；被裁掉的进 `stats_guard.deferred`，下个 tick 补 |

`10_000` 的下限不是"攒够才刷"：一个真实 run 写入的行数 = 段数 × 时步 ≫ 10⁴，被本 tick
触及的 chunk 必然过槛；下限只用来跳过仅有零星迟到写入、本 tick 根本没碰的 chunk。
压缩 chunk **不在**目标集合内——初稿曾在压缩 runner 里搭车 ANALYZE，终审否决撤除，
理由见下面的陷阱一节。

看护**不改 tick 的成败判定**：失败分两级——单 chunk 的 ANALYZE
失败逐 chunk 隔离（该条目在 `stats_guard.analyzed` 里记 `status: "failed"` +
`error`，剩余 chunk 照常尝试），guard 级失败（连接/候选查询）才写
`stats_guard.status = "failed"` + `error`；两级都不改 tick 返回码——统计漂移是渐进病，
下个 tick 重试即可，没资格把 unit 染红。停用开关：
`NODE27_AUTOPIPE_STATS_GUARD`，取值 `0` / `false` / `no` / `off`（去空白 +
不分大小写）之一即停用，其余值（含 `1`、`on`、未设）继续跑（#1647；此前只认
字面量 `off`，写 `0` 会静默继续跑）。停用时 summary 记 `skipped`，`reason`
仍是 `NODE27_AUTOPIPE_STATS_GUARD=off` 这个字面量——它指的是开关本身，不是
你写的那个值。

#### 复核（`pg_stat_user_tables`）

```sql
-- 前沿漂移量：哪些未压缩 chunk 攒着未被统计看见的修改
SELECT c.chunk_name, s.n_mod_since_analyze, s.last_analyze, s.last_autoanalyze
FROM timescaledb_information.chunks c
JOIN pg_stat_user_tables s
  ON s.schemaname = c.chunk_schema AND s.relname = c.chunk_name
WHERE (c.hypertable_schema, c.hypertable_name) IN (
    ('hydro', 'river_timeseries'),
    ('met', 'forcing_station_timeseries')
)
  AND c.is_compressed = false
ORDER BY s.n_mod_since_analyze DESC;
```

一个真跑过 guard 的 tick，其 summary JSON 的 `stats_guard.analyzed` 非空（逐**尝试**
一条，`status` 为 `ok`/`warning`/`failed`）；只有 `status: "ok"` 的条目承诺上面 SQL
里对应 chunk 的 `last_analyze` 刷到该 tick 时刻——`warning` 正是"发了 ANALYZE 但
`last_analyze` 未刷"（见下节陷阱），`failed` 是没执行成。

#### 陷阱：PG15 非 owner 的 ANALYZE 是静默跳过

PG 15 没有 `MAINTAIN` 权限位。非 owner（node-27 的 ingest 角色不一定是 chunk 的
owner）执行 `ANALYZE` **只发一条 WARNING 然后"成功"返回**——rc 是 0，统计没动。
所以 guard 在每条 ANALYZE 之后回读 `pg_stat_user_tables.last_analyze` 与执行前比对，
没刷新就把该条目记 `status: "warning"`（如实上报，不改 tick 返回码）。看到 warning
一律按"权限问题"查，别按"ANALYZE 没跑"查。回读走 autocommit 连接：ANALYZE 的累计
统计要到事务提交后才对后续事务可见，同事务内回读只会读到旧值。统计上报还可能有
亚秒级延迟，所以极快的 ANALYZE 偶发一次 warning 属正常——**连续**出现才是权限问题。

#### 陷阱：不要对裸压缩 chunk 名 ANALYZE

TimescaleDB 压缩时**特意保存** origin chunk 的 `pg_class` 统计
（`capture_pgclass_stats` → `restore_pgclass_stats`）：heap 被清空但 `reltuples`
保留——node-27 chunk 55 实证 heap 0 bytes 而 `reltuples = 266,888,192`。而
`ANALYZE <裸 chunk 名>` **绕过 hypertable 重定向**（`process_vacuum` 只在目标是
hypertable 时改道 compressed 兄弟表），落在那个空堆上把保留的统计清零。收益是零：
planner 对压缩 chunk 的成本估算读的是 **compressed 兄弟表**的统计。所以对压缩
chunk 只有一种正确写法——`ANALYZE <hypertable>`（走
`update_compressed_chunk_relstats`）。压缩 chunk 无 DML，autoanalyze 永不触发，
一旦清零就只能靠这条语句修回来。

### 4.8 权威表统计清零与标识列 trigram 等值陷阱 (`#1468`)

§4.7 治的是**前沿 chunk 的统计漂移**（有 churn、阈值太高）。本节治的是两件不同的
事：统计被**整体清零**后再也没有任何阈值能把它救回来；以及**统计新鲜也救不了**的
索引选择陷阱。两者在 #1341 回填战役里叠加，单次等值查找劣化 ~2,900x。

#### 成因一：崩溃恢复清零累计统计（清零型）

2026-08-21 只读诊断（node-27 生产 `nhms`，PG 15.2 / TSDB 2.10.2）：

| 证据 | 值 |
|---|---|
| `pg_stat_database.stats_reset` | NULL —— 从未显式 reset |
| autovacuum / scale_factor / threshold / track_counts | on / 0.1 / 50 / on（全默认） |
| `core.river_segment_crosswalk` | `reltuples` 154,630，`n_live_tup` 0，`last_analyze`/`last_autoanalyze` **双 NULL**，计数器全 0 |
| `met.canonical_grid_cell` | `reltuples` 296,100，同上 |
| `docker logs nhms-db` 第 12 行 | `2026-08-07 05:49:17 UTC … database system was not properly shut down; automatic recovery in progress`（容器 created 2026-08-07T05:49:16Z） |

`pg_class.reltuples` 保有旧值而 `pg_stat_*` 计数器归零，只有"累计统计被整体丢弃"
能解释：**PG15 在崩溃恢复时丢弃全部累计统计，且不写 `stats_reset`**。容器按
ADR 0002 是裸 `docker run` 创建的，重建时走了崩溃恢复。

关键后果：此后**零 churn 的表 `n_mod_since_analyze` 恒为 0**，默认阈值
（50 + 10%）也好、per-table 阈值也好，**永远不会再触发** autoanalyze。所以
per-table scale factor 只能覆盖 churn 型失效（新增 network、单行版本变更），
救不了清零型——两个机制缺一不可。

#### 修复腿：autopipe stats guard 的第二条腿

| 位置 | 触发 | 目标 | 上限 / 超时 |
|---|---|---|---|
| autopipe tick phase 3.5（与 §4.7 前沿腿同一处） | **每个 tick，不论本 tick 是否 ingest**——它的触发条件是统计缺席，不是前沿移动 | `core`/`met`/`hydro` 下 `relkind='r'` 且**非 hypertable** 的表中 `relpages > 0 AND last_analyze IS NULL AND last_autoanalyze IS NULL` 者 | 与前沿腿**共享**上限（每 tick 至多 3 张，按 `relpages` 降序）与 `statement_timeout = 120 s` |

hypertable 根表与 `_timescaledb_internal` 下的 chunk **明确排除**（根表 ANALYZE
会递归到 chunk；裸压缩 chunk 名 ANALYZE 会清零 TimescaleDB 保留的 origin 统计，
见 §4.7 陷阱一节）。回读自检、单表失败隔离、guard 级失败如实记录、**不改 tick
返回码**——全部与前沿腿同语义。停用开关 `NODE27_AUTOPIPE_STATS_GUARD=off`
**一并关闭两腿**（summary 两处都记 `skipped`）。

**怎么读**：tick summary JSON 打到 stdout，落在
`/home/nwm/autopipe-logs/autopipe.log`。修复腿在 `stats_guard.authority`。#3224 之后每个 tick
先写一行 digest，其中只有 `stats_guard.authority_status`；完整 summary（含下面的
`stats_guard.authority` 明细）只在该 tick 非 quiet 时跟在 digest 后面——修复腿只要分析了表、
有 `deferred` 或失败，这个 tick 就不是 quiet，明细一定在：

```jsonc
"stats_guard": {
  "status": "not_triggered", "reason": "no_run_ingested",   // 前沿腿：本 tick 没 ingest
  "analyzed": [], "deferred": [],
  "authority": {                                            // 修复腿：照常跑
    "status": "completed",
    "analyzed": [
      {"table": "core.river_segment_crosswalk", "relpages": 2180,
       "seconds": 0.42, "last_analyze": "2026-08-21T…Z", "status": "ok"}
    ],
    "deferred": []
  }
}
```

条目语义与前沿腿一致：`analyzed` 逐**尝试**一条；只有 `status: "ok"` 承诺
`last_analyze` 真刷到了；`warning` 是"发了 ANALYZE 但回读没刷新"（PG15 非 owner
静默跳过，见 §4.7），`failed` 是没执行成。

**生产上的权威读法就是上面这段 summary JSON，不是 `[stats-guard]` 进度行。**
`scripts/node27_autopipe_cron.sh` **不传** `--progress`，所以定时 tick 根本不打那
一行；它只在人工 `--progress` 跑时出现，形态与前沿段同构（腿级 status + 四个计数）：

```
[stats-guard] not_triggered: ok 0, warning 0, failed 0, deferred 0, authority completed: ok 1, warning 1, failed 1, deferred 1
```

`authority` 后面的 status 是**腿级**的：guard 级失败（连不上 / 候选查询炸）时
`analyzed` 为空、四个计数全 0，与"这一腿没活干"长得一模一样，只有 status 分得开
（`authority failed: ok 0, warning 0, failed 0, deferred 0`）。该行现在只要**任一
腿**有动作就打印——旧条件在 `not_triggered` 时整行抑制，恰好吞掉修复腿唯一干活的
那种 tick。

#### 复核 SQL（双 NULL 候选，期望 0 行）

```sql
-- 还有哪些普通表的累计统计是空的（修复腿的候选集，与代码同口径）
SELECT s.schemaname, s.relname, c.relpages, s.last_analyze, s.last_autoanalyze
FROM pg_stat_user_tables s
JOIN pg_class c ON c.oid = s.relid
WHERE s.schemaname IN ('core', 'met', 'hydro')
  AND c.relkind = 'r'
  AND c.relpages > 0
  AND s.last_analyze IS NULL
  AND s.last_autoanalyze IS NULL
  AND NOT EXISTS (
      SELECT 1 FROM timescaledb_information.hypertables h
      WHERE h.hypertable_schema = s.schemaname AND h.hypertable_name = s.relname
  )
ORDER BY c.relpages DESC, 1, 2;
```

一个跑过修复腿的 tick 之后这条应返回 **0 行**。持续非空 = 修复腿没跑（开关 off /
guard 级失败）或每条都 `failed`/`warning`——先看 summary，别先怀疑 SQL。

这条 SQL 的**取/舍口径由真库用例钉住**，不是靠字符串比对：
`tests/test_real_database_integration.py::test_stats_guard_repair_leg_analyzes_plain_authority_tables_and_skips_hypertables`
在 throwaway 库里把 `core`/`met`/`public` 三张普通表与一个 hypertable chunk 做成
同样的候选形态（先 ANALYZE 让 `relpages > 0`，再
`pg_stat_reset_single_table_counters` 造双 NULL），直接调修复腿并断言：`core`/`met`
两张被 ANALYZE 且 `status: "ok"`，`public.*`、hypertable 根表、
`_timescaledb_internal.*` chunk **一个都不入选**。

hypertable 根表还多一道：ANALYZE 不给继承父表写 `pg_class.relpages`，根表本来就被
`relpages > 0` 挡在外面，`NOT EXISTS` 删掉也没人发现。用例因此**直接改写根表的
`relpages`**（一次 catalog 写，只在 per-test throwaway 库里做）把它凑成除
`NOT EXISTS` 外每条谓词都满足的候选，再证明该子句是**唯一**排除者：出厂 SQL 不返回
根表、仅删掉 `NOT EXISTS` 块的变异 SQL 返回根表、且修复腿的入选集仍恰好是
`core`/`met` 两张。改这段 SQL 先跑它。

#### per-table autovacuum 参数（覆盖 churn 型）

000052 给四张 core 身份表加了参数，复核：

```sql
SELECT relname, reloptions FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE n.nspname = 'core'
  AND relname IN ('river_segment', 'river_segment_crosswalk',
                  'river_network_version', 'basin_version');
```

| 表 | 参数 | 为什么 |
|---|---|---|
| `river_segment`、`river_segment_crosswalk` | `autovacuum_analyze_scale_factor=0.01`、`autovacuum_analyze_threshold=500` | 新增一个 ~5k 段的 network 远不到默认 209k×10%，1% + 500 能过槛 |
| `river_network_version`、`basin_version` | `autovacuum_analyze_scale_factor=0`、`autovacuum_analyze_threshold=1` | 20 行的表，单行变更也远不到默认的 flat 50 |

#### 成因二：标识列上的 trigram GIN 等值陷阱（统计新鲜也不管用）

pg_trgm 1.6 起 `gin_trgm_ops` 支持 `=`，planner 因此把 trigram GIN 也算作**等值
查找**的候选。`river_segment_id` 是共享 ~34 字符前缀的长 slug
（`basins_jialingjiang_shud_shud_riv_` 14,673 条、`basins_zhaochen_*` ~9k 条），
这些前缀三元组的 posting list 几乎覆盖全表，GIN 成本模型严重低估。08-19 手工
ANALYZE **之后**实测 2,000 次等值查找：

| | 计划 | wall | buffers | 估算成本 |
|---|---|---|---|---|
| 默认 | Bitmap Index Scan `river_segment_id_trgm_idx` | **51,029 ms** | 2,560,171 | 0.72 |
| `enable_bitmapscan=off` | Index Only Scan `river_segment_pkey` | **17 ms** | 9,718 | 2.28 |

修法是**结构性**的：000052 把该索引改建在表达式 `lower(river_segment_id)` 上，
等值谓词在结构上无法匹配表达式索引，与统计新鲜度和成本估计都无关；search 侧
（`packages/common/model_registry.py` 列表路径 id 臂）改写成
`lower(rs.river_segment_id) LIKE <小写 pattern> ESCAPE '\'`，命中集合不变、
计划仍走该索引。完整机制、备选方案与约定见
[ADR 0004](../adr/0004-identifier-trgm-gin-equality-trap.md)。

**施加 000052 的运维口径**：首遍用 `uv run python -m packages.common.migrate`（autocommit 逐语句执行且写 `public.schema_migrations` 账本；`psql -f` 不写账本，会让下一次 bring-up/`run_qhh_cycle.sh` 静默重放）；重跑验证可 `psql -v ON_ERROR_STOP=1 -f` 直接跑，重跑幂等，**全文
没有任何对 `core.river_segment` 取 ACCESS EXCLUSIVE 的语句**——旧索引与上一次
`CREATE INDEX CONCURRENTLY` 中断留下的 INVALID 残骸都只 **RENAME**（`_legacy` /
`_invalid`，SHARE UPDATE EXCLUSIVE，不阻塞 MVT 读），新索引并发建成后再
`DROP INDEX CONCURRENTLY` 删掉这两个名字。非并发 `DROP INDEX` 即使删的是没有读者
的 INVALID 索引，也会锁**表**、在读流量下排队并被文件里的 `lock_timeout = '2s'`
打断（round-1 审查 C1）。所以中断后的恢复动作只有一个：**重跑该文件**；不要手工
`DROP INDEX`（要手工清也必须带 `CONCURRENTLY`）。看恢复是否干净：
`\di core.river_segment_id_trgm_idx*` 应只剩一个名字，且
`pg_index.indisvalid = true`。

> **迁移后必跑（#1774，§9.6）**：node-27 上任何 `packages.common.migrate` /
> `migration_apply` 之后，接着跑 `bash scripts/node27_provision_write_roles.sh`
> 并确认审计干净。迁移以 `nhms` 建表，新表在重跑之前归 `nhms` 所有：ingest 仍可
> 读写（default privileges），但其 `ANALYZE` 被静默跳过；若新建的是 hypertable，
> 压缩/保留两条 lane 会直接 `must be owner of hypertable` 报错。

`met.met_station` 的 `met_station_id_trgm_idx` 是 partial（`WHERE active_flag =
true`）：不带该谓词的等值查找结构上不可选它（实测走 `met_station_pkey`，
1.8 ms/500）；**带谓词的等值 join 会中招且随统计翻转**——2026-08-21 05:50Z 实测走
`met_station_active_basin_station_idx` Hash Join（22 ms/500），同日 08:32Z（PR #1666
E4 receipt，autovacuum 刷新统计后、无 schema 变更）翻为 Bitmap Index Scan
`met_station_id_trgm_idx`（0.33 ms/次，174 ms/500，29.6k buffers，~8×）。本 change
不改 met 侧，按 ADR 0004 约定对齐（表达式索引 + `forecast_store` search 臂改写）
路由到 #1669；复核 SQL：`EXPLAIN` 上述两种形态，带谓词形态出现
`met_station_id_trgm_idx` 即为陷阱复现。

#### 两项既有缓解的作用域（都不要再依赖）

- **2026-08-16 / 08-19 的手工 `ANALYZE`**：一次性的，只覆盖当时那三张权威表；
  crosswalk 与 `met.canonical_grid_cell` 当时并未修复。修复腿上线后不需要再手工做。
- **`PGOPTIONS='-c enable_bitmapscan=off'`**：只存在于 node-27 本地
  `run-campaign-v3.sh` 的**会话级**设置（该脚本不在本仓库内），随 #1341 战役结束
  消亡。000052 之后**不再需要**——不要把它固化进任何回填脚本，那只救一个消费者
  并掩盖根因。

### 4.9 Frontend `/` river-click GFS+IFS P95 evidence (#1970 → #1895 task 4.0)

The frontend river-click `P95 < 2 s` gate (also §4.0 stop-table G7) has a
shipping browser oracle after #1970: the public `/` map route, a gated
read-only locate/capture hook, a real browser click per sample, and a no-mock
serial sampler that publishes a schema-1.1 mode-0600 no-clobber receipt. **This section documents the exact merged
independent display command. Live PASS on 2026-09-26 (#1970 batch Q): three
public-site receipts (largest / median / smallest product network), P95 432.3 /
431.4 / 421.9 ms, all `BINDER: PASS`, receipt
`openspec/changes/archive/2026-09-26-river-click-trusted-pointer-dispatch/evidence/node27-live-receipt.md`.
A later run is judged on its own receipts. The display owner retains
execution/acceptance; #1895 retirement creates no new display project.**

- **Click mechanism (receipt schema 1.1, #1970 batch Q).** The gated global
  `window.__nhmsRiverClickEvidence` exposes exactly `locateRenderedRiver`,
  `armPointerCapture` and `takePointerCapture`; it never calls
  `onOverlayClick` or any product callback. Each attempt (warmup + 20):
  arm response observation → `armPointerCapture()` →
  `locateRenderedRiver(input)` (fit / idle / 16-px exactly-one match, then the
  located viewport point must be the map canvas per
  `document.elementFromPoint` and the product's own click-target resolution —
  station cluster → station → overlay river — must select that
  river, else `HOOK_POINT_OCCLUDED`) → `page.mouse.click(clientX, clientY)`
  exactly once (CDP `Input.dispatchMouseEvent`, trusted input through the
  product's MapLibre click path) → `takePointerCapture()`; t0 is that trusted
  pointer-down's `timeStamp` (same time origin as the page's
  `performance.now()`). A missing, untrusted or duplicated capture, or one more
  than 2 CSS px from the located point on either axis, is FAIL
  `CLICK_DISPATCH_INVALID`. A hook rejection is `HOOK_SELECTION_FAILED` with
  the closed hook code kept in the message (`hook <CODE>`, e.g.
  `hook HOOK_FEATURE_MISMATCH`). Receipts carry
  `click_dispatch=trusted_pointer_event`; the retired hook-dispatch schema-1.0
  receipts (t0 taken right before a direct `onOverlayClick`) are not
  comparable and the binder refuses them. Another difference: `page.mouse.click`
  moves the mouse before it presses, so the discharge hover prefetch of the
  latest product (`handleMapOverlayHover` → `prefetchHydroMetLatestProducts`)
  fires before the pointer-down; the 1.0 direct dispatch had no such step.
- **Only five env keys are read.** `PLAYWRIGHT_LIVE_BASE_URL`,
  `PLAYWRIGHT_LIVE_API_BASE_URL` (both bare HTTP(S) origins, root pathname, no
  userinfo/query/fragment), `PLAYWRIGHT_LIVE_RIVER_BASIN_ID`,
  `PLAYWRIGHT_LIVE_RIVER_SEGMENT_ID` (current live M11 pins — never copied from
  a historical receipt), and `PLAYWRIGHT_LIVE_RIVER_CLICK_RECEIPT_PATH`
  (absolute canonical path whose basename matches
  `nhms-frontend-river-click-live-evidence-[A-Za-z0-9._-]{1,96}.json`).
  Supplying any `PLAYWRIGHT_LIVE_RIVER_RUN_ID` / `_MODEL_ID` /
  `_BASIN_VERSION_ID` / `_RIVER_NETWORK_VERSION_ID` / `_CYCLE_TIME` /
  `_SCENARIO` override is a config FAIL. A **missing/unsafe receipt path**
  writes no file (BLOCKED diagnostic). A **supplied safe receipt path** with a
  missing URL publishes one `REQUIRED_ENV_MISSING` BLOCKED receipt; with a
  missing/invalid pin, malformed URL, or forbidden override it publishes one
  `CONFIG_INVALID` FAIL receipt.
- **Current-run binding** — create one new private run root and one unique
  absent receipt before each command; record the command start/end bracket and
  exit code; this is what ties the artifact to THIS run, not a shared
  test-results directory:

  ```bash
  REPO_ROOT="/home/nwm/NWM"
  RUN_ROOT=$(mktemp -d "$REPO_ROOT/.nhms-issue1895-riverclick-XXXXXX")
  test -d "$RUN_ROOT"    # exclusive direct creation; never mkdir -p reuse
  chmod 0700 "$RUN_ROOT"
  test "$(stat -c '%u' "$RUN_ROOT")" = "$(id -u)"
  test "$(stat -c '%a' "$RUN_ROOT")" = "700"
  RECEIPT="$RUN_ROOT/nhms-frontend-river-click-live-evidence-$(date -u +%Y%m%dT%H%M%SZ).json"
  CMD_START=$(date -u +%s)
  test ! -e "$RECEIPT"   # must be absent; the publisher never overwrites
  ```

- **Exact merged command** (one worker, zero retries; the pre-start hook flag
  is set inside the spec via `page.addInitScript`, never in the page URL; the
  command runs from REPO_ROOT and resolves the frontend package importer with
  `pnpm --dir` — the repo root has no package.json — so binder `schemas/...`
  paths also resolve, pinned to the package manager version):

  ```bash
  cd "$REPO_ROOT" || { echo "BLOCKED: REPO_ROOT unreachable"; exit 1; }
  set +e; \
  PLAYWRIGHT_LIVE_BASE_URL="${PLAYWRIGHT_LIVE_BASE_URL-}" \
  PLAYWRIGHT_LIVE_API_BASE_URL="${PLAYWRIGHT_LIVE_API_BASE_URL-}" \
  PLAYWRIGHT_LIVE_RIVER_BASIN_ID="${PLAYWRIGHT_LIVE_RIVER_BASIN_ID-}" \
  PLAYWRIGHT_LIVE_RIVER_SEGMENT_ID="${PLAYWRIGHT_LIVE_RIVER_SEGMENT_ID-}" \
  PLAYWRIGHT_LIVE_RIVER_CLICK_RECEIPT_PATH="$RECEIPT" \
  corepack pnpm@10.11.0 --dir "$REPO_ROOT/apps/frontend" run test:e2e:live-river-click; \
  CMD_EXIT=$?; set -e; \
  CMD_END=$(date -u +%s)
  test "$CMD_EXIT" = "0"
  ```

- **Schema/readback acceptance.** The independent display lane accepts only a receipt that is
  valid against `schemas/frontend_river_click_live_evidence.schema.json`
  (the semantic validator in `playwright.river-click-evidence.ts` enforces the
  same closed bounds before write), schema-`1.1` artifacts
  `nhms-frontend-river-click-live-evidence` with
  `click_dispatch=trusted_pointer_event`, parent
  mode 0700, file mode 0600 and link count 1, `status=PASS`,
  `warmup_count=1` (one complete discarded warmup), `accepted_count=20`,
  exactly 20 indexed samples, `percentile_method=nearest-rank`,
  `p95_ms < 2000` (equality fails `THRESHOLD_EXCEEDED`), `failure=null`,
  non-null origins/requested+rendered features/GFS+IFS identities, and
  `started_at <= ended_at == generated_at` (parsed, not lexicographic).

  Executable binder (run with `set -euo pipefail`; Node-20 stdlib single file,
  no runtime dependency; **PASS-only acceptance** — it rejects every non-PASS
  terminal; strict UTC RFC3339 calendar-valid timestamps, never permissive
  `Date.parse` and never lexicographic; the nearest-rank P95 is recomputed
  from the actual durations and every violated fact is one bounded fixed-shaped
  `BINDER:` line with exit 1 — no path/origin/identity/OS-error echo):

  ```bash
  test -f "$RECEIPT" && test ! -L "$RECEIPT"    # regular file, not a symlink
  test "$(stat -c '%u' "$RECEIPT")" = "$(id -u)"
  test "$(stat -c '%a' "$(dirname "$RECEIPT")")" = "700"
  test "$(stat -c '%u' "$(dirname "$RECEIPT")")" = "$(id -u)"
  test "$CMD_START" -le "$(stat -c '%Y' "$RECEIPT")"
  test "$(stat -c '%Y' "$RECEIPT")" -le "$CMD_END"
  test "$(stat -c '%s' "$RECEIPT")" -le 262144
  test "$(stat -c '%a' "$RECEIPT")" = "600"
  test "$(stat -c '%h' "$RECEIPT")" = "1"
  uv run check-jsonschema --schemafile schemas/frontend_river_click_live_evidence.schema.json "$RECEIPT"
  node "$REPO_ROOT/apps/frontend/scripts/river-click-receipt-binder.mjs" \
    --receipt "$RECEIPT" \
    --frontend-origin "$PLAYWRIGHT_LIVE_BASE_URL" \
    --api-origin "$PLAYWRIGHT_LIVE_API_BASE_URL" \
    --basin-id "$PLAYWRIGHT_LIVE_RIVER_BASIN_ID" \
    --segment-id "$PLAYWRIGHT_LIVE_RIVER_SEGMENT_ID" \
    --cmd-start "$CMD_START" --cmd-end "$CMD_END"
  ```

- **Stop behavior.** Missing/unsafe path → bounded `BLOCKED:` stderr
  diagnostic and no file. Missing/invalid pin, invalid URL/path, product/
  geometry absence, missing hook, hook rejection, invalid click dispatch
  (`CLICK_DISPATCH_INVALID`), sample/request/network/
  chart/timing error, per-sample or whole-run timeout, or `p95_ms >= 2000` →
  `FAIL` receipt published before a nonzero exit. Publication failure (target
  exists, parent identity drift, fsync/link/unlink/readback uncertainty) is
  terminal failure and never overwrites an older artifact.
- **Three pins (D4).** The lane stays single-pin; acceptance runs it once for
  each of three current product river networks.
  - **Networks:** from `/api/v1/basins`, keep the basins whose GFS and IFS
    `/api/v1/mvp/qhh/latest-product?identity_only=true` are both 200; rank
    their current `river_network_version_id` by
    `core.river_network_version.segment_count` (display read-only role,
    `BEGIN READ ONLY`); take the largest, the one nearest the median (among
    the rest after removing the largest and smallest; ties go to the smaller
    count) and the smallest. Fewer than three is BLOCKED, never padded.
  - **Pin:** the network's **single** `core.river_segment` row with
    `river_segment_id LIKE '%\_shud\_riv\_000001'`, read in the same
    `BEGIN READ ONLY` query — today `<basin_id>_shud_shud_riv_000001`, the
    discharge-layer id family the map actually renders. A match count other
    than 1 is BLOCKED (`exit 1`). **Never build the pin from the latest-product
    `model_id`:** it is a direct-grid variant `model_id` (e.g. `dg_be70a045…`), not the model-package id that prefixes segment ids (see #2644), and the
    built id 404s (measured on node-27, 2026-09-26); never use a `${basin}_shud`
    concatenation either. Its segment detail must return 200 before use.
    **Never use a `…_shud_reach_…` id:** segment
    detail answers 200 for both families, so preflight passes, but the rendered
    discharge feature carries the `shud_riv` id and the hook rejects with
    `HOOK_FEATURE_MISMATCH` (lane: `HOOK_SELECTION_FAILED`, message
    `hook HOOK_FEATURE_MISMATCH`).
  - **Read-only discovery** (evidence stays in the private `PIN_DIR` and is
    recorded with the receipts; it runs under `set -euo pipefail`, and the
    BLOCKED branch (fewer than three networks, or a network whose
    `_shud_riv_000001` match count is not 1) or a non-200 segment detail for
    any pin stops it with `exit 1`):

```bash
set -euo pipefail
REPO_ROOT="/home/nwm/NWM"
API="${PLAYWRIGHT_LIVE_API_BASE_URL:?set the bare API origin first}"
PIN_DIR=$(mktemp -d "$REPO_ROOT/.nhms-issue1970-riverclick-pins-XXXXXX")
chmod 0700 "$PIN_DIR"
curl -fsS --max-time 30 "$API/api/v1/basins?limit=500" > "$PIN_DIR/basins.json"
node -e 'for (const b of JSON.parse(require("fs").readFileSync(0, "utf8")).data) console.log(b.basin_id)' \
  < "$PIN_DIR/basins.json" > "$PIN_DIR/basin_ids.txt"
: > "$PIN_DIR/product_networks.tsv"
while read -r BASIN; do
  G=$(curl -sS --max-time 30 -o "$PIN_DIR/gfs-$BASIN.json" -w '%{http_code}' \
    "$API/api/v1/mvp/qhh/latest-product?source=GFS&identity_only=true&basin_id=$BASIN")
  I=$(curl -sS --max-time 30 -o "$PIN_DIR/ifs-$BASIN.json" -w '%{http_code}' \
    "$API/api/v1/mvp/qhh/latest-product?source=IFS&identity_only=true&basin_id=$BASIN")
  if [ "$G" = "200" ] && [ "$I" = "200" ]; then
    RNV=$(node -e 'process.stdout.write(JSON.parse(require("fs").readFileSync(0, "utf8")).data.river_network_version_id)' \
      < "$PIN_DIR/gfs-$BASIN.json")
    printf '%s\t%s\n' "$BASIN" "$RNV" >> "$PIN_DIR/product_networks.tsv"
  fi
done < "$PIN_DIR/basin_ids.txt"
RNV_LIST=$(cut -f2 "$PIN_DIR/product_networks.tsv" | sort -u | paste -sd, -)
# display_readonly runtime role (nhms_display_ro), read-only SELECT; no writer credentials
( set -a; . "$REPO_ROOT/infra/env/display.env"; set +a
  psql "$DATABASE_URL" -X -q -At -F "$(printf '\t')" -v ON_ERROR_STOP=1 -v rnvs="$RNV_LIST" <<'SQL'
BEGIN READ ONLY;
SELECT v.river_network_version_id, v.segment_count,
  (SELECT min(s.river_segment_id) FROM core.river_segment s
   WHERE s.river_network_version_id = v.river_network_version_id
     AND s.river_segment_id LIKE '%\_shud\_riv\_000001'),
  (SELECT count(*) FROM core.river_segment s
   WHERE s.river_network_version_id = v.river_network_version_id
     AND s.river_segment_id LIKE '%\_shud\_riv\_000001')
FROM core.river_network_version v
WHERE v.river_network_version_id = ANY (string_to_array(:'rnvs', ','));
COMMIT;
SQL
) > "$PIN_DIR/network_pins.tsv"
node - "$PIN_DIR" > "$PIN_DIR/pins.tsv" <<'JS' || { echo 'BLOCKED: pin discovery did not produce three pins' >&2; exit 1; }
const fs = require('fs')
const dir = process.argv[2]
const lines = (name) => fs.readFileSync(`${dir}/${name}`, 'utf8').split('\n').filter(Boolean).map((line) => line.split('\t'))
const networks = new Map(lines('network_pins.tsv')
  .map(([rnv, count, pin, matches]) => [rnv, { count: Number(count), pin, matches: Number(matches) }]))
const rows = lines('product_networks.tsv')
  .map(([basin, rnv]) => ({ basin, rnv, ...networks.get(rnv) }))
  .filter((row) => Number.isInteger(row.count))
  .sort((a, b) => a.count - b.count || a.basin.localeCompare(b.basin))
// Pin: the network's single discharge-layer `…_shud_riv_000001` segment in core.river_segment.
for (const row of rows) {
  if (row.matches !== 1) { console.error(`BLOCKED: ${row.rnv} has ${row.matches} _shud_riv_000001 segments`); process.exit(1) }
}
if (rows.length < 3) { console.error('BLOCKED: fewer than three product networks'); process.exit(1) }
const n = rows.length
const median = n % 2 ? rows[(n - 1) / 2].count : (rows[n / 2 - 1].count + rows[n / 2].count) / 2
const mid = rows.slice(1, -1).reduce((best, row) => (Math.abs(row.count - median) < Math.abs(best.count - median) ? row : best))
for (const [role, row] of [['largest', rows[n - 1]], ['median', mid], ['smallest', rows[0]]]) {
  console.log([role, row.basin, row.pin, row.count].join('\t'))
}
JS
while IFS="$(printf '\t')" read -r ROLE BASIN SEG COUNT; do
  BV=$(node -e 'process.stdout.write(JSON.parse(require("fs").readFileSync(0, "utf8")).data.basin_version_id)' < "$PIN_DIR/gfs-$BASIN.json")
  RNV=$(node -e 'process.stdout.write(JSON.parse(require("fs").readFileSync(0, "utf8")).data.river_network_version_id)' < "$PIN_DIR/gfs-$BASIN.json")
  CODE=$(curl -sS --max-time 30 -o /dev/null -w '%{http_code}' \
    "$API/api/v1/basin-versions/$BV/river-segments/$SEG?river_network_version_id=$RNV")
  echo "$ROLE $BASIN $SEG segment_count=$COUNT detail=$CODE"
  test "$CODE" = "200" || { echo "FAIL: $ROLE pin $SEG segment detail returned $CODE" >&2; exit 1; }
done < "$PIN_DIR/pins.tsv"
```

- **Three-receipt acceptance.** For each row of `pins.tsv`
  (largest / median / smallest) set `PLAYWRIGHT_LIVE_RIVER_BASIN_ID=<basin>`
  (column 2) and `PLAYWRIGHT_LIVE_RIVER_SEGMENT_ID=<pin>` (column 3, the
  network's single `…_shud_riv_000001`), then rerun the
  current-run binding prelude, the exact merged command and the binder above in
  a fresh private run root. The gate passes only when **all three** print
  `BINDER: PASS` (schema 1.1, `click_dispatch=trusted_pointer_event`, one warmup
  plus 20 samples, `p95_ms < 2000`). Any FAIL/BLOCKED is NO-GO and is recorded as
  such, never rerun until green. A `THRESHOLD_EXCEEDED` with complete samples
  is a product finding; `CLICK_DISPATCH_INVALID`, `HOOK_*` or
  `SERIES_REQUEST_INVALID` is a mechanism defect to fix. One exception, stated in
  `docs/runbooks/node-27-bringup-checklist.md` ("点不到的 pin", #3242): a run that
  ends before the warmup with `hook HOOK_POINT_OCCLUDED` has a pin nobody can
  click; that pin is replaced by the same role's next network, not failed.

Archive status:
- status: historical baseline
- current_authority: db/migrations/000060_river_timeseries_contract.sql; openspec/glossary.md
- superseded_by: none
- status_since: 2026-09-19
- archive_scope: section
- retained_for: record of the executed I8 expand/re-forward window and the #2382 reparse runner (deleted 2026-09-18, bd06c6ddc)

### 4.10 River narrow expand: fenced window and D12 reverse (#1987)

**Task 5.1 procedure; task 5.2 live receipt is pending.** This section does not
authorize a production window, release a CAPACITY HOLD, or certify production
PASS. Parent execution on node-27 passed all five disposable R1–R5 rows at NEW
SHA `3f4d5f9ee275cb12afb1b8eb8dd0919e3bd7e7fb`; production 5.2 remains pending.
The [rehearsal receipt](../../openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-09-12-i8-rollback/receipt.json),
raw transcript, manifest and exact driver are archived together in
`receipts/2026-09-12-i8-rollback/` under the shared change. Keep #1987 and 5.2
open; do not archive the shared OpenSpec change.
Scope is river expand `000059_river_timeseries_narrow_expand.sql`, not forcing
expand or river contract. Governing references are design D7/D11/D12 and fixture
`openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/fixtures/I8-1987.md`.

#### 4.10.1 GO record and pre-expand backlog

Before mutation record the named window owner, DBA, runtime/pin owner, capacity
hold owner, approved start/end/abort times, frozen OLD SHA
`5a86841c5496f56b6c2e6d725f6ecbecb9d49f2c`, and the exact reviewed NEW SHA.
The #2162 clean-tree/branch restore and cumulative master rollout need an
explicit decision, including the effective API **and autopipe** pin disposition.
Approval to merge is not window GO. Preserve foreign `60`/`90`/`91` drop-ins and
CAPACITY HOLD unless their owners explicitly authorize a particular change.
No mutation on the compute role and no rebuild of a shared environment is part of this procedure.

Re-inventory, do not infer live state from historical receipts:

- Record `git status --porcelain`, branch, upstream and full HEAD of
  `/home/nwm/NWM` and every effective runtime directory. The 2026-09-12
  observation was a clean `hotfix/node27-rollback-pre-2073` tree at a8db554d,
  with API and autopipe actually pinned to
  `/home/nwm/NWM-reslice-original-5a86841c` by
  `60-reslice-pin-original-5a86841c.conf`. A pull of the first tree does not
  update the second.
- Capture `systemctl --user cat` and `show` (`FragmentPath`, `DropInPaths`,
  `WorkingDirectory`, `ExecStart`, `MainPID`, `ControlGroup`, `UnitFileState`,
  `ActiveState`, `SubState`, `Result`) for display API, autopipe, compression,
  retention, resource governance and compression replay. Privately inspect the
  effective `PYTHONPATH`, `NODE27_AUTOPIPE_REPO` and wrapper env sources; redact
  secrets from the public record. Save exact env/drop-in bytes, modes/digests,
  enablement/mask state and hold state, not just a list of enabled timers.
- Record tested backup/restore location, original SHUD artifacts and all run
  identities needed for old reparse. Verify canonical text table OID, chunk
  ranges/bytes/compression and ledger through 000058. Contract already applied,
  missing original artifacts, an unexpected sibling, or incomplete backup is
  NO-GO. Archive baseline curve SQL/API and identity-probe miss plans before
  expand, with tool SHA and request identities.
- Current PGDATA (at this window) was `/data/GHDC/nhms-primary/pgdata`, bound at
  `/home/postgres/pgdata/data`; since 2026-11-05 it is
  `/home/nwm/nhms-primary/pgdata` (see the top of this runbook). #2273 is the prerequisite source/contract repair:
  corrected source binds capacity to that configured target, but the old
  deployed pinned runtime still cannot certify it with its `/home` comparator.
  Require the approved #2273 exact-head read-only receipt with resolved target,
  device identity, available bytes, projected peak and comparison outcome before
  I8; a source merge or old `/home` governance PASS is not headroom GO.
  Collect that proof from an isolated checkout/private env without switching
  production services or pins. Other criticals may keep the audit non-healthy.
  The eight independent `60` pins and unapproved foreign holds remain intact;
  #2280's missing route column belongs to I8's atomic window, not this repair.

Before expand, drain eligible legacy backlog using **§4.5's bound-1 override
lifecycle**, not cold move or compression replay. Enumerate actual chunk
range_end, bytes, watermark and lag; migration 000058 changed new chunks to
three days but did not reslice old chunks. Remeasure representative eligible
chunks of the current geometry; the seven-day 508 GB / 51-minute example is
not a current timeout estimate. For the selected bound-1 tick prove both
per-chunk statement budget and whole-tick wall budget, including the separate
cold-residency ExecStart leg and systemd TimeoutStartSec (the existing two-lane
budget preflight owns this check). Capture each physical compression result.
Future range_end/lag-ineligible chunks remain an explicit finite backlog.
Restore the exact prior env/drop-in and unit states through §4.5 on completion
or abort; never overwrite a foreign fence with the example env template.

#### 4.10.2 Stop, drain, restore, migrate, validate, start — in that order

Run under a private receipt directory with `umask 077`, `set -euo pipefail`.
Define `REPO`, `NEW_SHA` and the owner-approved restore branch in the signed
window record, not by copying today's master HEAD. Use the existing G4
quiescence inventory/lock checks, but stop **timers first**, then services.
The required display unit is `nhms-display-api.service`, not a node27-prefixed
alias. Set `REPLAY_DISPOSITION` from the signed inventory: `required` if the
compression replay unit is installed, or `absent-approved` only if its absence
and absence of detached replay processes were explicitly reviewed. This is
not permission to omit a missing required API/writer/timer. Other optional
units require the same inventory-derived explicit disposition before adapting
the list; missing required units or unknown LoadState always abort.

```bash
timers=(nhms-node27-autopipe.timer nhms-node27-timeseries-compression.timer
  nhms-node27-timeseries-retention.timer nhms-node27-resource-governance.timer)
services=(nhms-display-api.service nhms-node27-autopipe.service
  nhms-node27-timeseries-compression.service nhms-node27-timeseries-retention.service
  nhms-node27-resource-governance.service)
case "$REPLAY_DISPOSITION" in
  required) services+=(nhms-node27-timeseries-compression-replay.service) ;;
  absent-approved)
    test "$(systemctl --user show nhms-node27-timeseries-compression-replay.service -p LoadState --value)" = not-found ;;
  *) exit 1 ;;
esac
for unit in "${timers[@]}" "${services[@]}"; do
  test "$(systemctl --user show "$unit" -p LoadState --value)" = loaded
done
systemctl --user stop "${timers[@]}"
systemctl --user stop "${services[@]}"
for unit in "${timers[@]}" "${services[@]}"; do
  test "$(systemctl --user show "$unit" -p LoadState --value)" = loaded
  test "$(systemctl --user show "$unit" -p ActiveState --value)" = inactive
  substate="$(systemctl --user show "$unit" -p SubState --value)"
  result="$(systemctl --user show "$unit" -p Result --value)"
  case "$unit" in
    *.timer)
      case "$substate" in dead|waiting) ;; *) exit 1;; esac
      case "$result" in ''|success|n/a) ;; *) exit 1;; esac ;;
    *.service)
      test "$substate" = dead
      case "$result" in success|n/a) ;; *) exit 1;; esac
      test "$(systemctl --user show "$unit" -p MainPID --value)" = 0 ;;
    *) exit 1 ;;
  esac
done
```

Record each exact state; a missing unit/property is not a success. Never
substring-match `active` (it matches `inactive`), and never use a drain glob
that silently omits a writer. The empty Result case is only for a loaded timer
with no Result property; all services must report success or n/a. Timers do
not expose MainPID, so PID and empty-cgroup checks apply only to services.
Verify empty service cgroups, no detached parser/lifecycle processes, no held
`/tmp/autopipe.cron.lock`, `/tmp/nhms-node27-timeseries-lifecycle.lock` or
`/tmp/nhms-node27-timeseries-cold-residency.lock` (G4), and inspect
`pg_stat_activity`/`pg_locks` as the authorized DBA for this database, including
idle-in-transaction sessions. Do not terminate unrelated sessions blindly.
An active holder, unknown attribution, failed unit or partial drain is NO-GO:
remain stopped and resolve with the owner.

Keep ingress fenced until validated restart. Record outage start/end,
listener absence, unsuccessful direct API probes and public ingress/access-log
evidence: **no requests served between rename and restart**. A proxy may serve
a maintenance response, never data from an old worker. API stop alone does not
prove absence of another listener.

Only after drain: require a clean tracked tree and a reviewed disposition for
untracked files (retain the old `.venv`; never automatic stash/pop). A hotfix
without upstream cannot be pulled. Execute the owner-approved branch restore
first, without reset/force, then:

```bash
git -C "$REPO" diff --quiet
git -C "$REPO" diff --cached --quiet
git -C "$REPO" switch "$APPROVED_RESTORE_BRANCH"
git -C "$REPO" pull --ff-only
test "$(git -C "$REPO" rev-parse HEAD)" = "$NEW_SHA"
```

Any divergence or SHA mismatch aborts while stopped. Resolve effective pin
changes only as approved, capture their diff and `daemon-reload` while fenced.
Verify resolved API/autopipe `WorkingDirectory`, wrapper `ExecStart`,
`PYTHONPATH` and `NODE27_AUTOPIPE_REPO` all select the reviewed tree before
starting anything.

DBA runs §9.6 pre-write role audit, provisions `nhms_ingest_rw` before 000059
(migration explicitly transfers ownership to it), and records role membership
and owner. No PUBLIC fallback. Enumerate the **actual pending filenames**:
compare sorted `db/migrations/*.sql` with
`SELECT version FROM public.schema_migrations ORDER BY version`.
Require exactly `000059_river_timeseries_narrow_expand.sql`; missing ledger
history or any other pending file needs a separate approved migration plan.
Do not run accumulated master migrations blindly or invent a migration total.

With credentials bound privately in `DATABASE_URL` and the working directory
set to the reviewed repo, invoke the existing runner through the verified
active environment with `uv run --no-sync --project "$REPO" python`.
`--no-sync` forbids a dependency sync/rebuild during the production window;
verify that environment's interpreter and module roots before the window.

```bash
date -u +%FT%TZ
PGOPTIONS='-c lock_timeout=5s -c statement_timeout=120s' \
  uv run --no-sync --project "$REPO" python -m packages.common.migrate
date -u +%FT%TZ
```

Capture exit code and monotonic elapsed time as well as UTC brackets. 000059
is **one top-level DO statement**: report its single-statement wall time (and
runner overhead separately if measured), not fictional internal DDL timings.
Lock/statement timeout leaves the window stopped. Inspect ledger and physical
catalog before a separately authorized retry; the runner autocommits per
statement and earlier pending files are not an all-files transaction.

Runner session guard (#2277; the command above is unchanged and still valid):

- The runner itself now bounds lock waits. `lock_timeout` precedence is
  `NHMS_MIGRATE_LOCK_TIMEOUT` > a non-zero session value (the `PGOPTIONS`
  above, or a role/database setting) > default `5s`. An explicit
  `NHMS_MIGRATE_LOCK_TIMEOUT=0` is the only way to wait unboundedly; an empty
  value counts as unset. `statement_timeout` has no default: it comes only
  from `PGOPTIONS`/role settings or `NHMS_MIGRATE_STATEMENT_TIMEOUT`. An
  invalid value exits 1 before any statement, naming the variable.
- Before the first statement the receipt log carries exactly two lines, e.g.
  with the window command above:
  `Migration session lock_timeout=5s (source: client)` and
  `Migration session statement_timeout=2min (source: client)`
  (`source: session` = runner default/env; `client` = `PGOPTIONS`).
- On `55P03` the runner prints the failing file, the error, the effective
  `lock_timeout`, and up to 20 other sessions in this database with an open
  transaction, oldest first (pid, usename, application_name, state,
  wait_event_type, xact age, first 120 characters of the redacted query), then
  exits 1 without recording the ledger row. It never retries or cancels. For a
  non-superuser role the query text may read `<insufficient privilege>`. On
  `57014` it names the effective `statement_timeout`. A failure of the
  diagnostic itself prints `diagnostic unavailable: <class>` and keeps exit 1.
- CONCURRENTLY footgun: `CREATE INDEX CONCURRENTLY` waits on old transactions
  through the lock manager, so a lock timeout can leave an INVALID index that
  `IF NOT EXISTS` skips on retry. Fresh bring-up/rebuilds still apply the
  CONCURRENTLY files 000030–000054 under the default guard, and only 000052
  self-heals its INVALID index. After any lock-timeout failure on a
  CONCURRENTLY file, run
  `SELECT indexrelid::regclass FROM pg_index WHERE NOT indisvalid;` and drop
  the listed index from that file before retrying.

Before serving: confirm old canonical OID is now `_legacy`, new canonical OID
differs, canonical has key/enum-only fact shape and one-day dimension, expected
three indexes, key-form compression settings and owner `nhms_ingest_rw`.
Confirm `_legacy` facts/settings unchanged, parsed/published history routed
legacy, unparsed/new authority default narrow. Run §9.6 provisioning and strict
audit again after migration. Verify real representative narrow parse/read and
legacy routed read under the fence; no old parser may write the narrow table.
After approved API/autopipe service start, capture actual PID/cgroup and
`/proc/<pid>/cwd`, safe command-line/module root and full source SHA for **both**
processes (for a oneshot autopipe capture its execution receipt while alive).
A checkout HEAD alone is not runtime proof. Reopen ingress only after these
code/schema/read checks. Then restore only the originally active, authorized
timers **last**, preserving enablement/mask/hold states. Persistent timers can
fire immediately; never `enable --now` the whole family by default.

#### 4.10.3 D12 reverse — historical; the contract executed 2026-09-19, this rollback option is gone

Archive status:
- status: historical baseline
- current_authority: db/migrations/000060_river_timeseries_contract.sql; openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-09-19-i9-contract-window/README.md
- superseded_by: none
- status_since: 2026-09-19
- archive_scope: section
- retained_for: the record of the rollback option that existed between expand and contract, and of the post-D12 re-forward that was actually exercised on 2026-09-15; applies to §4.10.3 only

**Not executable.** Every object this procedure renames, updates or preserves is
gone: `000060_river_timeseries_contract.sql` dropped
`hydro.river_timeseries_legacy` (`:97`) and `hydro.hydro_run.timeseries_store`
(`:106`) on node-27 on 2026-09-19, 16:06:50–16:07:35 CST, rc=0, ledger 60 → 61
(receipt
[`receipts/2026-09-19-i9-contract-window/README.md`](../../openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-09-19-i9-contract-window/README.md);
post-state `to_regclass('hydro.river_timeseries_legacy') -> None`). The rename
pair below has nothing to rename back to, and the `UPDATE … SET
timeseries_store = 'legacy'` targets a dropped column. The section's own closing
sentence, "Contract removes this rollback option", is now past tense. **No
successor rollback procedure exists in this runbook.**

Repeat the same stop/drain and ingress fence. Preserve the narrow run identity
list, fact values/keys/windows, original SHUD artifact digests and both OIDs.
Refuse if `_narrow_rollback` already exists or either expected source is absent.
Within a bounded-lock transaction, the exact D12 rename pair is:

```sql
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '120s';
ALTER TABLE hydro.river_timeseries RENAME TO river_timeseries_narrow_rollback;
ALTER TABLE hydro.river_timeseries_legacy RENAME TO river_timeseries;
COMMIT;
```

The target after `RENAME TO` is unqualified PostgreSQL syntax; both tables stay
in `hydro`. While still stopped deploy/select the frozen pre-change OLD code
for API **and** parser, then execute
`UPDATE hydro.hydro_run SET timeseries_store = 'legacy';`.
Verify restored canonical OID/text shape, old effective runtime roots and
roles before starting old code. **Allowed intermediate state: legacy route
with retained narrow rows.** Old code reads only canonical text; prior
narrow-only runs are absent until reparsed. Existing legacy runs remain
readable/reparseable. Record this visibility loss explicitly, not as successful
data recovery. Start services only after validation and timers last.

Reparse each affected run from its original SHUD artifacts with the **actual
old parser**, never INSERT SELECT from retained narrow rows as a substitute.
Prove exact run/network/basin/segment keys, text identities, valid-time window,
variable/unit/QC and expected values, plus old public reader responses for
both original legacy and former narrow runs. Missing artifacts/proof means
STOP: retain `_narrow_rollback`. Under a fresh fence, lock both tables, verify
the owned rollback OID and complete reparse evidence in the DROP transaction,
then and only then `DROP TABLE hydro.river_timeseries_narrow_rollback;`.
Never CASCADE and never drop the only copy. Verify both old reads and unchanged
forcing catalog/settings after DROP. The disposable driver exercises a real
missing-reparse refusal before this successful path (R5).

D12 retains `hydro_run.timeseries_store` **and** the 000059 ledger row. Ordinary
`packages.common.migrate` skips it; that is not re-expansion. A run created
during rollback can inherit default `narrow` even while old code writes text.
The approved explicit reattempt while `_narrow_rollback` is retained is the
I8 executor's **post-D12 re-forward** (OpenSpec `node27-post-d12-reforward`):
`reprepare` admits a fresh state from hash-pinned prior D12 provenance
(`state.json`, `narrow-routes-before-reverse.json`) and read-only verifies
both OIDs, owners, ledger (history plus 000059, nothing pending), narrow
shape and that every retained run's `run_id`/`parsed_at` is unchanged since
D12; `reforward` repeats that inside the fence and then, in one transaction,
reattaches (OLD → `river_timeseries_legacy`, `_narrow_rollback` →
`river_timeseries`) and derives routes: retained runs `narrow`, other parsed
runs (including rollback-window OLD parses that kept default `narrow`)
`legacy`, unparsed `narrow`. It never deletes ledger rows, drops the rollback
table or reruns 000059, and any failure recovers through this same D12.
A failure before the reattach transaction commits recovers without writing a
new `narrow-routes-before-reverse.json`; cite the original D12 state as
provenance again (nothing was written before reattach, so it still verifies).
The DROP path above remains the only alternative, and is required before any
from-scratch expand. No automatic ledger deletion, implicit reclassification
or unreviewed recovery shortcut. Contract removes this rollback option — and
did, on 2026-09-19; see this subsection's archive block.

**Transitional cold tier does not cover `_legacy`.** The canonical-only cold
allowlist is unchanged; discovery by compression/retention is not cold-move
eligibility.

#### 4.10.4 Disposable rehearsal setup and invocation (not a live receipt)

Parent/operator provisions two disposable clones on node-27: OLD at the full
pin above, NEW at the recorded reviewed SHA containing exactly migrations
through 000059. Use a private Python 3.11 venv with the NEW lockfile dependencies
(`uv sync --python 3.11` in that disposable clone); do not rebuild the shared
production env. The driver imports integration fixture helpers but does not
invoke pytest. No production SHUD dataset is needed: the existing
`_seed_authority`/`_write_rivqdown` fixture produces four output segments, three
hours and deterministic discharge values 1–12 m3/s after real unit conversion.
The second run uses the same sample bytes with a distinct authoritative run
key. Both OLD and NEW accept this fixture contract without source patches.

The archived NEW SHA `3f4d5f9ee275cb12afb1b8eb8dd0919e3bd7e7fb` intentionally
predates this docs-only PR; it pins the runtime code exercised, not the later
documentation commit. After temporary `.workplans/issue-1987/` driver cleanup,
reproduce from the checked-in exact archive, not a missing temporary source.
On node-27, set `DOCS_REPO` to the checkout containing this receipt archive,
then copy and verify the executable bytes before invocation:

```bash
cp "$DOCS_REPO/openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-09-12-i8-rollback/rehearse_river_rollback.py.txt" \
  /home/nwm/tmp/i8-1987/rehearse_river_rollback.py
printf '%s  %s\n' \
  162ce696b9ee50fb2075e9ea79a849cf31d77eb1d5ce00035c9eea8f8affbcb2 \
  /home/nwm/tmp/i8-1987/rehearse_river_rollback.py | sha256sum --check -
REHEARSAL_NEW_SHA=3f4d5f9ee275cb12afb1b8eb8dd0919e3bd7e7fb
```

This archived `.py.txt` is rehearsal evidence, not an installed runtime
script. Python invocation below does not require executable file permissions.

Create a dedicated fresh container named `nwm-i8-1987-*`, label
`nhms.i8.disposable=true`, from the exact production **image ID**, with only
fresh private anonymous Docker volumes (no bind/live mounts), bridge networking
and `127.0.0.1:<non-5432-port>:5432`. Do not reuse a volume from another
container. Parent independently archives image comparison, isolated mount
ownership and container creation command; driver checks image, label, mounts
and port mapping without printing container environment. Provision a new empty
database named `i8_1987_<unique_suffix>` and disposable superuser credentials
(historical migrations need extensions/role bootstrap). `postgres` is only
the provisioning database, never the scenario DSN. Stop any other connections
to the disposable DB; no runtime services attach to it.

Bind `I8_REHEARSAL_DSN` privately in the process environment: explicit
`host=127.0.0.1`, port, dedicated dbname, user/password only (optional sslmode).
No service files, socket endpoints, hostaddr overrides or production DSNs.
Do not shell-trace secrets. The driver rechecks this policy in every old/new
worker and supplies fresh `PYTHONPATH`/cwd, avoiding module-cache collision:

```bash
TMPDIR=/home/nwm/tmp uv run --project /home/nwm/tmp/i8-1987/new python \
  /home/nwm/tmp/i8-1987/rehearse_river_rollback.py \
  --old-repo /home/nwm/tmp/i8-1987/old \
  --new-repo /home/nwm/tmp/i8-1987/new \
  --new-sha "$REHEARSAL_NEW_SHA" \
  --container nwm-i8-1987-oracle \
  --production-image-id "$PRODUCTION_IMAGE_ID" \
  --receipt "$RECEIPT_ROOT/rollback.json" \
  --artifacts "$RECEIPT_ROOT/shud-artifacts"
```

Receipt file and artifact directory must not already exist. Capture stdout as
the raw JSONL transcript; inspect it independently. Receipt contains source and
script/migration/artifact digests, version/image evidence, actual subprocess
commands, SQL elapsed times, OIDs, identities, expected-value assertions,
R1–R5 results and ordinary-migrate skip output. Errors omit libpq exception
text/credentials. A nonzero exit or missing row is failure, never a partial
PASS. Archive the exact temporary driver, digest, invocation, transcript and
structured receipt under the change's `receipts/` before removing the temporary
driver and only the owned disposable resources. The parent-observed R1–R5
PASS above is disposable evidence only; no production execution/PASS is claimed.

#### 4.10.5 Task 5.2 live evidence and abort gates

Acquire and archive the following against the actual runtime SHA, window and
request pins. Disposable R1–R5 is rollback correctness, not capacity/performance:

| Evidence | Acquisition / limit |
|---|---|
| Migration | Pending filenames, owner/audit, bounded one-statement wall time, ledger, OIDs, no-serving interval and effective API/autopipe source proof above. |
| First narrow chunk | After one complete daily cycle, `chunks_detailed_size('hydro.river_timeseries')`, ranges, full-cycle run provenance and bytes. A just-created empty chunk is not this measurement. |
| Two network pins × three storage states | SHJ-NJ plus one small network; frozen basin/network/run/model/segment/scenario/cycle/window. Measure narrow uncompressed, physically narrow compressed, and legacy, with shipped curve SQL and local single-source forecast-series API. |
| D11 bounds | At least five warm SQL samples: P95 ≤300 ms; API warm P95 ≤500 ms. Segment key in Index Cond or segmentby pruning, Rows Removed by Filter / returned ≤10, shared hit ≤5000. Archive actual EXPLAIN (ANALYZE, BUFFERS), request/result identity and sample distribution. |
| Probe losses | Before/after identity-existence **miss** branch and QHH fallback CTE EXPLAIN, including hydro_display and both tile stats probes; enumerate coverage losses from omitted indexes. Single-table predicate proxies are not real-query latency proof. |
| Registry | Authoritative scheduler pass artifact/SHA/time: active, runnable, selected, excluded and exclusion provenance. Read the evidence of the compute role; no mutation there. A node-27 count guess is not the registry. |
| Lifecycle | One real compression and retention tick enumerating canonical and `_legacy`, per-table candidates/results and legacy_chunks; actual live env/budget pins. Enumeration with zero eligible new chunks is **not** physically compressing a new narrow chunk or proving compressed-state performance. |
| Working set | Actual governance receipt with uncompressed_bytes, daily_ingest_bytes, next_compressible_at, watermark/projection_status and projected_peak_bytes. #2273's `/home` comparator remains invalid for destination capacity; separately approved destination proof is mandatory. |
| Display | `/` SHJ-NJ, one medium and one small network: GFS/IFS curves, no identity cross-talk, three archived screenshots; `/ops` reachable; existing bringup C1–C4 deny-write/runtime/publication evidence. Single-basin screenshot-free C4 alone does not satisfy three-basin evidence. |

The existing #1895 performance oracle has pre-expand segment-binding/name and
canonical chunk-discovery assumptions; the compression benchmark/live-evidence
lineage also has legacy SQL/name/token assumptions. Do not label their refusal
or an old run as new narrow evidence. Require a reviewed store-aware executor
or separately reviewed exact-query manual acquisition, including both network
pins, before closing these gates. For the SQL/API legs that executor is the
PGDATA workload CLI under "Retained PGDATA and display workloads": acquire its
`--evidence-kind live` receipt by that section's procedure, since an isolated
receipt never implies live acceptance, and check that its
`server.system_identifier` equals node-27's (the `server` block described there). The #1895 oracle and the compression
benchmark/live-evidence lineage above remain unrepaired.
Live lag and range_end may delay the first eligible one-day narrow chunk by
days; schedule the compressed-state leg later, never force production
compression just to fill the receipt. River-only expand does not imply forcing
is already narrow.

**Any fact Seq Scan or order-of-magnitude query-shape regression blocks
contract.** Missing evidence leaves 5.2 open. Browser click P95 belongs to
issue #1970 (§4.9), separate from these SQL/API bounds. **The §4.10.6 reparse receipts plus
zero in-window legacy-routed runs and no shape regression (replacing fourteen daily
receipts plus zero legacy chunks) belong only to #1988**; neither an in-window tick nor a disposable
empty legacy table satisfies that gate.

#### 4.10.6 Reparse in-window legacy runs into the narrow store (#2382)

After the re-forward, runs parsed before T0 stay routed `legacy`. The runner
`scripts/node27_river_narrow_reparse_backfill.py` (deleted in bd06c6ddc, #2500;
this subsection is the historical procedure) reparsed each in-window
`published`/`superseded` run from its SHUD `.rivqdown`. Each run is one
transaction: row lock, route flip, parser write, count check, commit (design:
`openspec/changes/node27-river-narrow-reparse-backfill/design.md`). Runs outside
`NODE27_TIMESERIES_RETENTION_WINDOW_DAYS` stay `legacy` and are dropped with the
table at contract time. **Production `run` requires a separate explicit GO.**

Runtime: publish the reviewed script bytes to
`~/.local/state/issue1987-tools/<commit>/`, run them with the live NEW interpreter
and `PYTHONPATH=/home/nwm/NWM`, through a transient `systemd-run --user` unit
whose launcher builds `DATABASE_URL` in memory from `infra/env/node27-ingest.env`
(role `nhms_ingest_rw`), scrubs `PG*`, and sets `OBJECT_STORE_ROOT`,
`OBJECT_STORE_PREFIX` and the retention window from the live env files. Never
pass a DSN in argv. `plan` and `verify` also run under the display read-only role.

1. `plan --receipt-dir D`: candidates by status, estimated rows, newest/oldest
   cycle, legacy route counts (in/out of window), and compressed narrow chunks
   overlapping the range. Check `df -h / /home` against ≈179 B/row
   uncompressed.
2. Pilot: `run --go <token> --limit 20 --concurrency 4 --deadline <UTC+2h>`.
   The unit holds the lifecycle mutex. Compression (exit 2) and retention
   (exit 1) ticks during the run are expected refusals, not incidents.
   Autopipe may log a lock wait on a run being reparsed, since the row lock
   lasts a whole parse; it retries next tick. The runner first runs its
   `seed_runs` one at a time to create the missing one-day chunks, because
   concurrent chunk creation deadlocks on `hydro_run`. `transient` lines in
   `runs.jsonl` (`40P01`/`55P03`) are requeued lock collisions, not failures.
   Derive rows/s from `runs.jsonl` `seconds`/`rows_written`, then choose the
   concurrency and deadline for the full run.
3. Full run: the same command without `--limit`. Optionally add
   `--end-time-after` when the contract date is fixed, since runs aging out
   before it need no reparse. Exit 3 (`deadline`/signal) or a killed unit is
   resumable: rerun the same command; committed runs are already `narrow`.
   Exit 1: read `runs.jsonl` failures before rerunning; the failure budget stops
   early by design. Exit 2: refused, nothing mutated (GO, mutex, decompress
   budget, config).
4. `verify --sample 50` (read-only): every sampled run `pass`. Any mismatch
   blocks #1988.
5. After the unit ends, confirm that the next compression tick compresses the
   backlog, and run the governance receipt. A read-only count of legacy routes
   with `end_time > now() - window` must be 0 before #1988 opens.

### 4.11 Compression/ingest advisory fence (`#2713`)

**Why it exists.** On 2026-10-04 the periodic compression lost two `40P01`
deadlocks to output-parser write transactions, after 35 and 20 minutes of
copying, and made zero progress that tick. The same day at 14:36 the retention
`drop_chunks` lost a `40P01` to a parser transaction on the FK-referenced
`hydro.hydro_run`. A parser write is one transaction: its probe takes
AccessShare on every chunk and its DELETE requests RowExclusive on every chunk,
even when planning prunes the DELETE to a few chunks. `compress_chunk` holds a
lock that conflicts with RowExclusive while it copies and then upgrades to
AccessExclusive; `drop_chunks` takes AccessExclusive on the FK-referenced
tables. The lifecycle flock (`node27_timeseries_lifecycle_lock`) leaves autopipe
out on correctness grounds, which says nothing about lock liveness.

**Semantics** (`packages/common/timeseries_compression_fence.py`). One advisory
key per canonical hypertable **family**, in the two-int4 keyspace
`(2713, crc32(canonical name))`: `met.forcing_station_timeseries_legacy` shares
the key of `met.forcing_station_timeseries`, as `hydro.river_timeseries_legacy`
shared that of `hydro.river_timeseries` until `000060` dropped it on 2026-09-19
(the fence code still maps the river name; see "legacy store" in `openspec/glossary.md`).
Ingest writes only the canonical table, but a legacy sibling references the same
FK tables (`core.river_segment`,
`hydro.hydro_run`, `met.met_station`, `met.forcing_version`), so compressing or
dropping a legacy chunk locks the relations a canonical writer holds; a separate
legacy key would leave that cycle open (node-27 still carries
`met.forcing_station_timeseries_legacy` chunks that both lanes reach). The
forcing legacy sibling is transitional: the forcing contract, migration
`000066` (§4.12, executed 2026-11-06), dropped it; the forcing family now
has one member as the river family has had since `000060`.

- every production ingest write transaction on `hydro.river_timeseries` or
  `met.forcing_station_timeseries` tries the fence **shared, transaction-scoped,
  non-blocking** (`pg_try_advisory_xact_lock_shared`) as the **first statement
  of the write transaction** — before `hydro_run ... FOR UPDATE`, before any
  `met_station` / `forcing_version` write, before any probe. Taken later, the
  locks already held re-create the cycle. The writers are
  `workers/output_parser/parser.py::upsert_river_timeseries`,
  `packages/common/forcing_domain_handoff_apply.py::_apply_with_cursor` and
  `workers/forcing_producer/store.py::replace_forcing_timeseries`;
  `tests/test_timeseries_compression_fence_wire_site_invariant.py` fails on any
  new unfenced write site;
- compression (before each `compress_chunk`) and retention (before each
  `drop_chunks`) take the fence **exclusive, session-scoped, with a bounded
  `lock_timeout` wait**, in a fresh session holding no other lock. The wait
  therefore happens before any copy or drop. Once that exclusive request is
  queued, PostgreSQL refuses every new shared try, so in-flight writers drain
  and no new one starts.

**Operational effect: a daily quiet window.** While one chunk compresses
(about 20-35 min per narrow chunk, at most the per-tick bound, 2 a day) or one
chunk is dropped, ingest writes on that family defer to later autopipe
ticks instead of failing. A deferred run is not marked failed and keeps its
status; the next tick re-registers, re-applies and re-parses it.

| Code (literal string) | Where produced | What it means / where to see it |
|---|---|---|
| `OUTPUT_PARSE_COMPRESSION_FENCE_BUSY` | parser CLI stderr (both subcommands, click and argparse legs) | The parse rolled back before any statement; `hydro_run.error_code` is NOT written. The autopipe tick records the run as `outcome="skipped"`, `reason` = this code, `stage="parse"`; it does not count toward the tick rc. |
| `HANDOFF_APPLY_COMPRESSION_FENCE_BUSY` | forcing apply report `unavailable_reasons[].code` | The handoff apply rolled back untouched. Tick: `outcome="skipped"`, no decline row. |
| `FORCING_PRODUCE_COMPRESSION_FENCE_BUSY` | forcing producer CLI stderr | The timeseries replace rolled back; `met.forecast_cycle` is NOT marked failed. The compute role is DB-free, so this only appears on a DB-backed producer. |

**Compression knob and budget.** `NODE27_TIMESERIES_COMPRESSION_FENCE_WAIT_MS`
(compression env, default 900000) bounds the fence wait. It is charged against
`COMPRESS_TIMEOUT_MS`: `compress_chunk` runs with `statement_timeout =
COMPRESS_TIMEOUT_MS - measured fence wait`, so the per-chunk legs (leg 1
`ceil(compress/1000) + 300 <= wrapper wall`, leg 2) are unchanged. The runner
refuses, before any DB connection, a value that is not strictly below
`COMPRESS_TIMEOUT_MS` — including the trap of lowering `COMPRESS_TIMEOUT_MS` to
900000 or below without also setting the knob.

**Tick-deadline guard.** The per-chunk legs do not bound a whole tick: with
`bound` chunks the fence waits add up to `bound × FENCE_WAIT_MS` on top of the
compress time (§4 "Per-tick capacity", Wall constraint). So before taking the
fence for each chunk the runner checks, on a monotonic clock started at process
entry, `elapsed + FENCE_WAIT_MS/1000 + 300 > wrapper wall`; once true, that
chunk and every later selected chunk are recorded `deferred_contended` without
being attempted, and the tick ends `deferred` (exit 0) instead of being `TERM`ed
by the wrapper `timeout` during a fence wait. With the defaults the last chunk
may start its fence at `3900 - 900 - 300 = 2700 s` into the tick. A guard
deferral carries `contended_on: "tick_deadline"` and no
`fence_wait_elapsed_ms`. Tell deferrals apart by `contended_on` (schema 2.3),
not by that field: a `relation_lock` deferral carries it too. The guard bounds the
fence-wait share only: compress time after the fence is still governed by the
Wall constraint.

Derivation of the default (D0.5, node-27, 2026-10-04, during catch-up): 5-6
output-parser write transactions run concurrently, each open for at least
300 s; a fuller sample was still in progress when this was written. The queued
exclusive request only has to outlast the transactions already in flight (new
ones are refused), so 15 min covers that sample with margin. Charged against
the 3600000 ms default it still leaves at least 2700 s for `compress_chunk`,
against about 1100 s measured per narrow chunk. Re-derive it if the longest
parser transaction during catch-up approaches 900 s, or if
`COMPRESS_TIMEOUT_MS` is lowered.

**Retention.** The drop takes the same exclusive fence, bounded by the
existing `NODE27_TIMESERIES_RETENTION_LOCK_TIMEOUT_MS`. A fence wait that
expires is a `55P03` and renders through the existing #1664 segment —
`RETENTION_DROP_FAILED:<schema>.<chunk>: lock-contention(55P03): compression
fence on ... not acquired within the bounded wait` — with no receipt change, so
the §8.6 item 7 escalation rule counts it like any other refused tick.

**Receipt (schema 2.2; `contended_on` since 2.3).** A chunk whose fence wait
expired is `selected[].mutation_state = "deferred_contended"` with its
`fence_wait_elapsed_ms` and `contended_on: "fence"`; nothing was copied and it
stays eligible. A chunk the tick-deadline guard deferred has the same
`mutation_state`, `contended_on: "tick_deadline"` and no
`fence_wait_elapsed_ms`. `deferred_contended_count` counts every deferral
(the `relation_lock` kind of the next section included), and
`budget.fence_wait_ms` records the effective knob. Outcome `deferred` (no failure, at least one deferral) exits 0;
any real failure still makes the tick `partial` and exit 1. A committed chunk
also carries the `fence_wait_elapsed_ms` it was charged.

**Starvation: when to escalate.** One `deferred` tick needs no action: the
chunk is retried by the next daily tick. Escalate on the pattern, mirroring the
retention rule in §8.6 item 7: three or more CONSECUTIVE days with outcome
`deferred`, or four or more `deferred` ticks within one week.

First read `contended_on` of the deferred chunks in the receipt (a receipt
older than schema 2.3 has no such field: there, a deferred chunk with
`fence_wait_elapsed_ms` is the first kind and one without it the second):

- `fence`: the chunk timed out on the fence. Ingest never drained within the
  fence wait. Check the longest parser transaction (`pg_stat_activity` where
  `application_name = 'nhms-output-parser'`) and the uncompressed backlog
  before raising the knob.
- `tick_deadline`: the chunk was skipped by the tick-deadline guard: the
  earlier chunks used up the wrapper wall. Handle it under the §4 Wall
  constraint and the per-tick bound. Do not raise `FENCE_WAIT_MS` for this
  case: a larger fence wait trips the guard earlier.
- `relation_lock`: another session held a lock on the chunk when
  `compress_chunk` asked for its own. See the next section. Do not raise
  `FENCE_WAIT_MS` for this case either: the fence was acquired, and a larger
  fence wait only narrows the room the lock timeout must fit in.


**Manual ops SQL is not fenced.** `scripts/ops/node27_1729_*.sql` and
`scripts/ops/node27_2621_*.sql` write these hypertables without the fence. Run
them only while holding the lifecycle flock
(`/tmp/nhms-node27-timeseries-lifecycle.lock`, e.g. `flock -n` around the
`psql` call) or with the compression and retention timers stopped.

#### Relation-lock timeout of the compress statement (`#3380`)

The fence orders compression against **fenced writers**. It does nothing about
any other session that holds a lock on the chunk. After `compress_chunk` has
rewritten the data it takes `AccessExclusiveLock` on the uncompressed chunk; an
unfinished transaction that holds `ACCESS SHARE` on the chunk or on its
hypertable (a long read, a session left idle in a transaction) makes that
request wait, and **every reader that arrives afterwards queues behind the
waiting request**.

- 2026-11-19: the river chunk's rewrite finished after about eight minutes;
  the statement then waited until `statement_timeout` cancelled it at
  05:25:00Z, 52 minutes later. Seven read queries were cancelled by their own
  statement timeouts during that wait (04:47, 05:00, 05:02, 05:17Z); on the
  days around it the log has no such line at all. Who held the lock is not
  known: `log_lock_waits` is off on this instance.
- Reproduced on TimescaleDB 2.10.2 (throwaway instance, 2026-11-25): with a
  reader transaction open, `SET lock_timeout = 3000` makes the statement end
  after about 3.8 s with `canceling statement due to lock timeout` (55P03),
  the chunk stays uncompressed, and the queued reader returns at once.

So the compress statement runs under its own short `lock_timeout`:

| Key | Default | Rule |
|---|---|---|
| `NODE27_TIMESERIES_COMPRESSION_LOCK_TIMEOUT_MS` | 5000 (in code; a live env file without the key keeps working) | positive integer, strictly less than `compress_timeout_ms - fence_wait_ms` |

It is not the fence wait. The fence is an advisory lock that blocks nobody,
so it can wait fifteen minutes; a relation-lock wait stalls readers for as
long as it lasts, and the display role's own `statement_timeout` is 30 s.

**How it reads in a receipt (schema 2.3).** `budget.lock_timeout_ms` records
the value. A chunk whose compress statement hit the lock timeout is recorded
after the usual read-only reconcile as `mutation_state: "deferred_contended"`
with `contended_on: "relation_lock"`, without an `error`; the tick goes on to
its next chunk and, if nothing failed, ends `deferred` with exit 0. Every
`deferred_contended` chunk now says why: `fence`, `relation_lock` or
`tick_deadline`. A statement timeout is still a failure
(`failed_before_mutation`, `QueryCanceled`, outcome `partial`, non-zero exit).

**What it costs.** The rewrite before the lock request is thrown away (about
eight minutes for a river chunk). A lock that conflicts at the start of
`compress_chunk` (an anti-wraparound autovacuum on the chunk, a manual
`VACUUM`) also ends as a `relation_lock` deferral, with nothing lost.

**When it repeats.** One `relation_lock` deferral needs no action. The chunk
is no longer the newest eligible one the next day, so whether it is selected
again depends on the per-tick bound (§4 "Per-tick capacity"; the selection gap
is tracked in `#3380`). If the same hypertable shows `relation_lock` on
consecutive ticks, look for the blocker. The compress request itself is
visible for at most the lock timeout, at an unpredictable moment after the
rewrite, so do not wait for it: list who holds a lock on the chunk named in
the receipt (`selected[].chunk_schema` / `chunk_name`), at any time of day,
oldest transaction first:

```sql
SELECT a.pid, a.usename, a.application_name, a.state, a.xact_start, l.mode, left(a.query, 80)
FROM pg_locks l
JOIN pg_stat_activity a ON a.pid = l.pid
WHERE l.locktype = 'relation'
  AND l.granted
  AND l.relation = '<chunk_schema>.<chunk_name>'::regclass
ORDER BY a.xact_start;
```

A session `idle in transaction` with an old `xact_start` is the usual
finding. A blocker that only appears during the tick is not caught this way;
`log_lock_waits` would record it, and turning that on is an operator
decision. Ending a session is an operator decision too (`oncall-sql.md`); the
runner never cancels another session.

### 4.12 Forcing contract: migration `000066` (`#1993`) — EXECUTED 2026-11-06

**Status: EXECUTED on node-27, 2026-11-06T00:39:35Z**, owner-approved, on the
fresh cluster rebuilt 2026-11-05 (the legacy table held 32 kB, zero rows; every
timer was already off). node-27 no longer has `met.forcing_station_timeseries_legacy`
or `met.forcing_version.timeseries_store`; passages of this runbook that describe
them describe history. The procedure below is kept as the record of how it was run.

| Execution receipt | |
|---|---|
| applied on node-27 | 2026-11-06T00:39:35Z, `/home/nwm/NWM` at `594912c7b` (synced from `b0831d6ce` in the same window), ledger `000066_forcing_timeseries_contract.sql` = 1 row |
| receipt | [`receipts/2026-11-06-i14-forcing-contract-window/README.md`](../../openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-11-06-i14-forcing-contract-window/README.md) |

Governing references: fixture
`openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/fixtures/I14-1993-task82.md`
(D0, D5, D6), spec `specs/forcing-narrow-store/spec.md` requirement "The forcing
contract SHALL mirror the river contract", and the river precedent
(`000060_river_timeseries_contract.sql`, receipt
[`receipts/2026-09-19-i9-contract-window/README.md`](../../openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-09-19-i9-contract-window/README.md)).

#### 4.12.1 What the migration will do

One `DO` block, hence one transaction: it either drops both objects or changes
nothing.

- **Refuses** while any `met.forcing_version` row is routed `legacy` with a
  `cycle_time` inside the retention window. The window is
  `GREATEST(21, nhms.retention_window_days)`: 21 days is a floor, the GUC can only
  widen it. `cycle_time` is nullable; a legacy-routed row with a NULL
  `cycle_time` counts as inside the window.
- **Refuses** when the routing column is already gone but the legacy table still
  exists (a half-applied or hand-edited catalog).
- Otherwise drops `met.forcing_station_timeseries_legacy` (its primary key,
  indexes including `forcing_station_timeseries_qhh_latest_window_idx`, chunks,
  both foreign keys and its grants go with it) and then
  `met.forcing_version.timeseries_store` (its default and CHECK go with it).
- Keeps `forcing_version_key`, `station_key`, the three `met.forcing_*` enums and
  the narrow `met.forcing_station_timeseries` with its two indexes.
- Replays as a no-op once both objects are gone. A replay is not lock-free,
  though. If the block committed and its ledger row was never written (the
  runner records the row in a separate autocommit statement,
  `packages/common/migrate.py:233-239`), the next run executes the file again:
  both refusal branches are skipped, `DROP TABLE IF EXISTS` finds nothing and
  locks nothing, and `ALTER TABLE met.forcing_version DROP COLUMN IF EXISTS`
  still takes ACCESS EXCLUSIVE on `met.forcing_version` before it finds the
  column absent. The wait for that lock is bounded by the migrate lane's
  `lock_timeout`; the lock is held for the remainder of that near-empty block.

**There is no down migration.** The legacy facts are unlinked at COMMIT.
Recovery from a wrong apply is restore-from-backup.

A restore does not bring the wide table back for good either. Restoring a
backup taken before `000061` and migrating it to head renames the wide table to
`met.forcing_station_timeseries_legacy` and routes every version that has rows
in it `legacy` (`000061`); if all of those versions have a non-NULL `cycle_time`
older than the retention window, `000066` then passes its own gate and drops
the table in the same run. That is by design and of the same nature as the
river contract `000060`: the contract keeps nothing retention would already
have removed. The runner has no target-version argument, so a backup restored
in order to read old wide-table facts must not be migrated from a checkout that
contains `000066`.

#### 4.12.2 Standing constraints between merge and the window

Two constraints hold until the window in §4.12.4 has been executed. The first
starts at the merge of the PR that carries `000066`; the second is already in
force (see its text). Both are operator discipline; nothing in the code
enforces them.

1. **No pull of `/home/nwm/NWM` before 2026-10-16** unless the owner has
   explicitly accepted the `end_time` cohort (fixture `I14-1993.md` D0). The
   autopipe reads its scripts from that tree on every tick, so a pull made for
   any unrelated issue deploys the routing-free write and refresh side at once,
   with no restart. Verification uses the separate checkout
   `/home/nwm/nwm-2785-verify`.
2. **No migrate entry point against the node-27 production database from any
   checkout that contains `000066_forcing_timeseries_contract.sql`, until the
   owner-approved window.** The boundary is the checkout and the DSN, not a
   pull of `/home/nwm/NWM`: the runner resolves its migration directory from
   its own module file (`MIGRATIONS_DIR`, `packages/common/migrate.py:16`) and
   its target from `DATABASE_URL` (`:383-384`), so whichever tree it is started
   from supplies the files, and whichever database the DSN names receives
   them. The constraint therefore starts the moment any checkout on node-27
   contains the file, and one already does: the verify checkout
   `/home/nwm/nwm-2785-verify` has been at a head that contains `000066` since
   2026-10-12 (the shape-gate receipt was measured from it). It applies equally
   to every later checkout or worktree on node-27 that contains the file,
   `/home/nwm/NWM` included once it is pulled.

   The migration's own gate has been satisfiable since 2026-10-09 (zero
   in-window legacy-routed versions by `cycle_time`), so the file does not
   protect itself against being applied in passing: **any** migrate run from
   such a checkout with the production DSN, for any issue, executes the `DROP`
   with no window, under live traffic. `packages.common.migrate` has no
   target-version argument and applies every pending file.

   A run from the verify checkout **before** `/home/nwm/NWM` is pulled is the
   worse case, not the milder one. Until that pull and a restart, the running
   display API and the autopipe are the pre-#2901, routing-aware code
   (`/home/nwm/NWM` was at `b0831d6ce`, the parent of the #2901 merge, when the
   receipt was taken), and that code reads `met.forcing_version.timeseries_store`.
   Dropping the column underneath it turns those statements into
   `column does not exist` errors, on top of the unfenced lock.

   pytest's throwaway-database fixtures are not affected.
   `integration_database_url` and `throwaway_database_url`
   (`tests/conftest.py`) always create and drop a separate
   `nhms_it_<uuid>` database (`_integration_database_name`) on the server they are pointed at,
   and that database, never the one named in the DSN, is what a test migrates;
   running the integration suite from the verify checkout stays allowed. That exemption covers those
   fixtures only, not a migrate entry point started by hand with the same DSN.
   Since #3376 the server they are pointed at on node-27 is the throwaway instance of
   `scripts/node27_integration_pg.py`, not this postmaster: per-test `CREATE DATABASE` /
   `DROP DATABASE` here stalled the autovacuum launcher
   (`node-27-database-container-operations.md` sections 7.1 and 8).

   The entry points that reach the apply loop, none of which may be run that
   way:

   | entry point | how it applies pending files |
   |---|---|
   | `uv run python -m packages.common.migrate` | directly |
   | `make migrate`, `make reset-db` | `Makefile:18-20,27` calls the module |
   | `scripts/apply_smoke_migrations.py` | its own loop over the same `MIGRATIONS_DIR`, using the module's `apply_migration`. It does **not** call `configure_migration_session` or `ledger_disk_mismatches`: no default `lock_timeout`, no ledger/disk check. It is written for local databases without TimescaleDB, and nothing in it refuses a production DSN |
   | `scripts/run_qhh_cycle.sh` | `:504-510`: `apply_smoke_migrations.py` by default (`QHH_USE_SMOKE_MIGRATIONS` defaults to `1`), the module otherwise. An ambient `DATABASE_URL` is used (`:393-397`) only when it is what the checkout's own `scripts/local_pg.sh url` prints, or with `QHH_ALLOW_FOREIGN_DATABASE=1`; anything else is refused at `:123` before the first write (#3580) |
   | `scripts/run_qhh_backend_smoke.sh` | `:238-244`: same switch, same default; the same `DATABASE_URL` rule at `:127` |
   | `scripts/run_qhh_cycle.sbatch` | indirect: `:54` execs `run_qhh_cycle.sh` |
   | `scripts/run_qhh_continuous.py` | indirect: runs `run_qhh_cycle.sh` (`:323`) or submits `run_qhh_cycle.sbatch` (`:414`) per cycle; the Slurm lane compares `DATABASE_URL` with the helper's on the submit host first |

   So the default QHH path reaches `000066` through the smoke runner, which
   would wait for the `DROP`'s locks with no timeout of its own.

   None of these is on a node-27 timer path: the timers are autopipe, download,
   and the alert / retention / compression / governance units, and none of them
   migrates. The exposure is a person running one of the entry points above by
   hand.

A migration for another issue that has to land on node-27 in that interval
waits for the window, or the window is brought forward. There is no third
option that keeps `000066` unapplied.

#### 4.12.3 Gates before the window (all read-only)

1. **Gate count is 0**, re-measured at execution time (it moves with the clock):

   ```sql
   SELECT count(*) FROM met.forcing_version
   WHERE timeseries_store = 'legacy'
     AND (cycle_time IS NULL OR cycle_time > now() - make_interval(days => 21));
   ```

   Compare the deployed `NODE27_TIMESERIES_RETENTION_WINDOW_DAYS` with the
   migration's floor of 21. If the deployment's window is wider, set
   `nhms.retention_window_days` to it for the migrate session; never narrower.
2. **Shape-gate receipt confirmed** (fixture D5). The probe and judge are
   `receipts/2026-10-11-i14-forcing-shape-gate/probe.py` and `gate.py` under the
   change directory. The probe runs read-only from the verify checkout and
   records every forcing reader statement on master with its plan; the judge
   exits non-zero on any Seq Scan of `met.forcing_station_timeseries` or one of
   its chunks. A tripped criterion blocks applying `000066` and goes to the
   owner.

   ```bash
   cd /home/nwm/nwm-2785-verify
   DATABASE_URL=... PYTHONPATH=$PWD .venv/bin/python \
     openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-10-11-i14-forcing-shape-gate/probe.py \
     --out /home/nwm/tmp/forcing-shape-gate.json
   .venv/bin/python \
     openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-10-11-i14-forcing-shape-gate/gate.py \
     /home/nwm/tmp/forcing-shape-gate.json
   ```

   Every reader is called once to obtain its statement and then measured once
   under `EXPLAIN ANALYZE`, each bounded by the probe's 120 s
   `statement_timeout`. One of the eight,
   `qhh_production_bootstrap.dynamic_forcing_count`, counts a model's fact rows
   across every forcing version and has no predicate on the fact table's keys,
   so its measured leg would read the whole hypertable until the timeout. Pass
   `--plan-only-for qhh_production_bootstrap.dynamic_forcing_count` to the probe
   to take its plan without executing it; the judge then reports that statement
   as not measured, and its plan is still judged. Expect that statement's plan
   to show a fact-table scan: that is the shape the reader has always had, not
   one `000066` introduces, and whether it blocks the apply is the owner's
   decision, not the judge's.

   **Expected outcome: with that flag the gate cannot exit 0.** Reader 8 has no
   key predicate, so its plan carries the Seq Scans the judge counts as
   violations, and its ANALYZE leg is reported as skipped; either alone keeps
   the exit code non-zero. Do not read the exit code as the verdict on the
   other seven: readers 1–7 are each judged by their own `PASS` line. The
   2026-10-12 measurement is recorded in
   [`receipts/2026-10-11-i14-forcing-shape-gate/README.md`](../../openspec/changes/archive/2026-11-05-timeseries-narrow-store-expand-contract/receipts/2026-10-11-i14-forcing-shape-gate/README.md):
   7 `PASS`, reader 8 `FAIL`, gate line
   `SHAPE GATE: RED (8 expected, 1 violating, 0 incomplete)`, exit 1. Whether
   reader 8 is accepted as a documented exception is the **owner's decision and
   is still pending**; until it is made this gate is not confirmed.

3. **The routing-free code is the running process, not just the tree.** To be
   true before the window, and not true yet: `/home/nwm/NWM` must be at a
   commit containing #1993's first cut (PR #2901) and the display API must
   have been restarted since that pull. When the shape-gate receipt was taken
   (2026-10-12) the tree was still at `b0831d6ce`, the parent of the #2901
   merge. Check the process (`/proc/<pid>/cwd`, start time against the pull),
   not `git log`.
4. **No TimescaleDB background job is attached to the legacy hypertable:**

   ```sql
   SELECT count(*) FROM timescaledb_information.jobs
   WHERE hypertable_schema = 'met'
     AND hypertable_name = 'forcing_station_timeseries_legacy';
   -- expected: 0
   ```

   Zero is what the deployment implies: compression and retention are explicit
   script calls, not policies (§9.2). A non-zero count means **stop**: dropping
   the table with a policy job attached is not covered by the migration's
   tests.

#### 4.12.4 Window procedure (to be executed; owner approval required)

Use the superuser lane (`nhms`) for the migrate and the post-state checks, as
the river window did: `public.schema_migrations` is not readable by
`nhms_ingest_rw`. Assert that user-systemd is reachable
(`XDG_RUNTIME_DIR=/run/user/$(id -u)`) before stopping anything. Run under a
private receipt directory with `umask 077` and `set -euo pipefail`, as §4.10.2
does; `RECEIPT_DIR` below is that directory.

**Binding the superuser DSN.** `packages.common.migrate` reads `DATABASE_URL`
after `load_dotenv()` (`packages/common/migrate.py:383-384`). `load_dotenv()`
is called with its default `override=False`, so a `.env` it finds does **not**
replace a `DATABASE_URL` already exported in the shell; with nothing exported,
whatever that `.env` names is what gets migrated. Export the superuser DSN
explicitly and prove what it is before using it. The `000065` window
(2026-09-28) took it from the replay lane's env file, the one lane that runs as
`nhms` (§9.2), and the same source is used here:

```bash
umask 077
RECEIPT_DIR="/home/nwm/tmp/forcing-contract-$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$RECEIPT_DIR"
REPO=/home/nwm/NWM
DATABASE_URL="$(grep '^DATABASE_URL=' "$REPO/infra/env/node27-timeseries-compression-replay.env" | cut -d= -f2-)"
export DATABASE_URL
test "$(psql "$DATABASE_URL" -Atc 'SELECT current_user')" = nhms
test "$(psql "$DATABASE_URL" -Atc 'SELECT current_database()')" = nhms
```

Never print the DSN. If either `test` fails, stop: the migrate must not run on
a DSN that has not been identified.

1. Re-measure gate 1 of §4.12.3 and re-confirm gates 2, 3 and 4.
2. **Pending set is exactly `000066`, judged by file, not by row count.** Every
   file in `db/migrations/` other than
   `000066_forcing_timeseries_contract.sql` must have a row in
   `public.schema_migrations`; the ledger also carries rows for files that no
   longer exist, so a count proves nothing.

   ```bash
   cd "$REPO"
   comm -23 <(ls db/migrations/*.sql | xargs -n1 basename | sort) \
            <(psql "$DATABASE_URL" -Atc "SELECT version FROM public.schema_migrations" | sort)
   # expected output, exactly one line:
   # 000066_forcing_timeseries_contract.sql
   ```

   Any other line means another migration would be applied in the same run:
   stop.
3. **Record which timers are active, before touching any of them.** The
   restore in step 6 starts only the timers this file lists as `active`; without
   it "restore only those" cannot be carried out. The unit lists are those of
   §4.10.2 plus the download pair:

   ```bash
   export XDG_RUNTIME_DIR=/run/user/$(id -u)
   timers=(nhms-node27-autopipe.timer
     nhms-node27-download@GFS.timer nhms-node27-download@IFS.timer
     nhms-node27-timeseries-compression.timer nhms-node27-timeseries-retention.timer
     nhms-node27-resource-governance.timer)
   services=(nhms-display-api.service nhms-node27-autopipe.service
     nhms-node27-download@GFS.service nhms-node27-download@IFS.service
     nhms-node27-timeseries-compression.service
     nhms-node27-timeseries-retention.service nhms-node27-resource-governance.service)
   for unit in "${timers[@]}" "${services[@]}"; do
     test "$(systemctl --user show "$unit" -p LoadState --value)" = loaded
   done
   for unit in "${timers[@]}"; do
     printf '%s %s %s\n' "$unit" \
       "$(systemctl --user show "$unit" -p ActiveState --value)" \
       "$(systemctl --user show "$unit" -p UnitFileState --value)"
   done | tee "$RECEIPT_DIR/timers-before.txt"
   ```

   `nhms-node27-timeseries-compression-replay.service` has no timer; give it
   the `REPLAY_DISPOSITION` treatment of §4.10.2 (`required` adds it to
   `services`, `absent-approved` asserts `LoadState` is `not-found`).
4. **Stop the display API. Pause the timers and wait for a running tick to
   end.** This is forcing-specific. `DROP TABLE` on the legacy table takes
   ACCESS EXCLUSIVE on `met.forcing_version` and `met.met_station` through its
   foreign keys (measured on a local TimescaleDB 2.10.2 catalog, 2026-10-11),
   and the autopipe writes `met.forcing_version` on every tick; the river
   window had no live writer in that position. The QHH read path holds both
   tables, so the API is stopped for the migration as in the river window.
   Pause these timers as well, and confirm no unit of theirs is mid-run:

   | timer | why it is paused |
   |---|---|
   | `nhms-node27-autopipe.timer` | writes `met.forcing_version` and the narrow fact table, whose foreign keys reference `met.met_station` |
   | `nhms-node27-timeseries-compression.timer` | enumerates the legacy table's chunks from the catalog; `compress_chunk` there locks the same FK-referenced tables |
   | `nhms-node27-timeseries-retention.timer` | same, through `drop_chunks` |
   | `nhms-node27-download@GFS.timer`, `nhms-node27-download@IFS.timer` | write into `met` — see below |
   | `nhms-node27-resource-governance.timer` | its collection SQL enumerates every hypertable chunk, the legacy table's included: `hypertable_size_breakdown` and `largest_chunks` read `timescaledb_information.chunks` with no hypertable filter and resolve each chunk through `::regclass` into `pg_relation_size` / `pg_total_relation_size` (`packages/common/node27_resource_governance_collection.py:528-559`). A run that overlaps the drop either holds a lock the `DROP` waits for or loses a chunk mid-statement. Daily at 04:10 UTC, `Persistent=true` |

   **The download lane does write into `met`.** Established from the repository,
   not from a role name: `scripts/node27_download_once.sh` requires
   `DATABASE_URL` (the `nhms_download_rw` DSN of
   `infra/env/node27-download.example`), `nhms-gfs` / `nhms-ifs download` build
   their adapter with `PsycopgMetStore.from_env()`
   (`workers/data_adapters/gfs_adapter.py::GFSAdapter.from_env`, `ifs_adapter.py::IFSAdapter.from_env`), and that store
   writes `met.data_source` and `met.forecast_cycle`
   (`packages/common/met_store.py::PsycopgMetStore.ensure_data_source`,
   `::upsert_forecast_cycle`, `::update_forecast_cycle`). It does **not** write
   `met.forcing_version`, `met.met_station` or either forcing fact table, so it
   does not contend for a lock `000066` takes; it is paused because fixture D6
   pauses every `met` writer for the window and the pause costs one skipped
   tick.

   Stop the timers first so nothing new starts, stop the display API, then let
   a tick that is already running finish instead of killing it:

   ```bash
   systemctl --user stop "${timers[@]}"
   systemctl --user stop nhms-display-api.service
   for unit in "${services[@]}"; do
     for _ in $(seq 1 180); do
       case "$(systemctl --user show "$unit" -p ActiveState --value)" in
         inactive|failed) break ;;
       esac
       sleep 10
     done
   done
   ```

   Then verify with the second `for unit in "${timers[@]}" "${services[@]}"`
   loop of §4.10.2, unchanged, over the arrays of step 3: every unit `loaded`
   and `inactive`, timers `dead`/`waiting`, services `dead` with `MainPID` 0
   and `Result` `success` or `n/a`. A unit still running after the wait, or a
   failed one, fails that loop: NO-GO, stay stopped and resolve with the owner.

   Drain check, also as in §4.10.2: no held `/tmp/autopipe.cron.lock` or
   `/tmp/nhms-node27-timeseries-lifecycle.lock`, and no other session holding
   or awaiting a lock on the three relations the `DROP` locks. Run it on the
   superuser DSN: `pg_stat_activity` masks other users' sessions for a role
   without `pg_read_all_stats` (§9.2).

   ```sql
   SELECT a.pid, a.usename, a.application_name, a.state, a.xact_start,
          l.relation::regclass AS relation, l.mode, l.granted
   FROM pg_locks l
   JOIN pg_stat_activity a USING (pid)
   WHERE l.relation IN (to_regclass('met.forcing_station_timeseries_legacy'),
                        'met.forcing_version'::regclass, 'met.met_station'::regclass)
     AND a.pid <> pg_backend_pid();
   -- expected: 0 rows
   SELECT pid, usename, application_name, state, xact_start
   FROM pg_stat_activity
   WHERE datname = current_database() AND pid <> pg_backend_pid()
     AND state LIKE 'idle in transaction%';
   -- expected: 0 rows
   ```

   The first query covers the three parent relations only; a session holding
   nothing but a chunk of the legacy table surfaces as a lock timeout in
   step 5, which is a clean refusal. Do not terminate a session whose owner is
   unknown.
5. **Apply**, on the superuser lane bound above, through the verified active
   environment exactly as the river window did (§4.10.2). `--no-sync` forbids a
   dependency sync or environment rebuild during the window:

   ```bash
   cd "$REPO"
   date -u +%FT%TZ
   PGOPTIONS='-c lock_timeout=5s -c statement_timeout=120s' \
     uv run --no-sync --project "$REPO" python -m packages.common.migrate
   date -u +%FT%TZ
   ```

   The runner prints its effective `lock_timeout` and `statement_timeout`
   before the first statement (§4.10.2, "Runner session guard"); keep both
   lines in the receipt.

   A lock timeout is a clean refusal, and so is a statement timeout: the block
   rolls back and no ledger row is written. Find the session holding the lock
   and retry; do not raise the timeout blindly. `lock_timeout` bounds the wait for a lock, not how long the
   migration holds its own, and the legacy relation files are unlinked at
   COMMIT.
6. **Verify**, then restore:

   ```sql
   SELECT to_regclass('met.forcing_station_timeseries_legacy') IS NULL AS legacy_table_gone,
          NOT EXISTS (SELECT 1 FROM information_schema.columns
                      WHERE table_schema = 'met' AND table_name = 'forcing_version'
                        AND column_name = 'timeseries_store') AS routing_column_gone,
          to_regclass('met.forcing_station_timeseries') IS NOT NULL AS narrow_present,
          (SELECT count(*) FROM public.schema_migrations
           WHERE version = '000066_forcing_timeseries_contract.sql') AS ledger_rows;
   -- expected: t | t | t | 1
   SELECT indexname FROM pg_indexes
   WHERE schemaname = 'met' AND tablename = 'forcing_station_timeseries' ORDER BY 1;
   -- expected: forcing_station_timeseries_narrow_pkey, forcing_ts_version_variable_time_key_idx
   ```

   Re-run `scripts/node27_provision_write_roles.sh` (§9.6, mandatory after any
   migrate). Start the display API; confirm the QHH latest-product endpoint and
   one station series answer. Restore only the timers that were active before
   the window, last, from the file written in step 3:

   ```bash
   systemctl --user start nhms-display-api.service
   # ... endpoint checks above ...
   while read -r unit active _; do
     if [ "$active" = active ]; then systemctl --user start "$unit"; fi
   done < "$RECEIPT_DIR/timers-before.txt"
   for unit in "${timers[@]}"; do
     printf '%s %s\n' "$unit" "$(systemctl --user show "$unit" -p ActiveState --value)"
   done | tee "$RECEIPT_DIR/timers-after.txt"
   ```

   `start`, not `enable --now`: the enablement recorded in step 3 is left as it
   was, and a timer that was inactive before the window stays inactive. The
   first two columns of `timers-after.txt` must equal those of
   `timers-before.txt`. `Persistent=true` timers whose slot passed during the
   window (governance at 04:10 UTC) fire as soon as they are started. Confirm
   one autopipe tick completes green.
7. Record the timeline, the gate readings, the pending-set output, the
   post-state and the first green tick as the execution receipt, link it in the
   table at the top of this section and change the status line. Until then this
   section stays "NOT YET EXECUTED".

#### 4.12.5 After the window

`scripts/ops/node27_2621_delete_rename_leftovers.sql` (#2621, not yet applied)
holds in both catalog states: with the legacy table present it expects its two
foreign keys and probes it, with the table absent it expects neither and skips
the probe with a NOTICE. It may run before or after `000066`.
`scripts/ops/node27_1729_delete_evidence_basin.sql` is executed history
(2026-09-24) and names the two legacy foreign keys in an equality check; it
will refuse on a contracted catalog and is not to be re-run.

## 8. Gated DB retention (`timeseries-db-retention`)

The retention runner
(`scripts/node27_timeseries_retention.py`, issue #855) drops chunks
strictly older than the drop window from the two D3
detail hypertables `hydro.river_timeseries` and
`met.forcing_station_timeseries` via TimescaleDB `drop_chunks`. The window
width is `NODE27_TIMESERIES_RETENTION_WINDOW_DAYS` (default 30 d; template
and node-27 live both 30 d since 2026-11-09, #3106) — always read the live
value off the box rather than assuming the default.

**The lane runs in exactly one mode: archive gate `disabled` (#1370).**
`NODE27_TIMESERIES_RETENTION_ARCHIVE_GATE=disabled` is REQUIRED; unset, empty,
`enabled`, or any other value refuses with `RETENTION_CONFIG_INVALID`, exit 2,
and no receipt. Enforce was originally hard-gated on two archive receipts, but
neither can ever be produced again — the archive lane is permanently retired
under
[`docs/adr/0002-node27-timeseries-hot-cold-tiering.md`](../adr/0002-node27-timeseries-hot-cold-tiering.md)
**Revision 2026-08-11** — so the gate that consumed them was retired with them
(issue #1369 introduced the explicit `disabled` mode; #1370 made it the only
one). Chunks are therefore dropped with **no archive backstop and no restore
lane**. Every receipt records the mode in its `archive_gate` object, so the
deletion stays deliberate and auditable rather than a silent bypass. See §8.4
for the enforce preconditions and §8.5 for how to read the receipt.
Compression state is
never a gate — compressed chunks older than the window are exactly the
retention target (H3 divergence from #851).

Related documents:

- Design record: `openspec/changes/tier-node27-timeseries-storage/design.md`
  fixture block "Workflow Fixture: Issue #855" (H1–H17 pins). That fixture is
  frozen and still describes the two-receipt gate; for what the runner accepts
  today, this section and #1370 are the authority.
- Architecture record:
  [`docs/adr/0002-node27-timeseries-hot-cold-tiering.md`](../adr/0002-node27-timeseries-hot-cold-tiering.md).
- Display carve-out (ADR 0001): [`docs/adr/0001-station-forcing-history-api-boundary.md`](../adr/0001-station-forcing-history-api-boundary.md). The
  runner is never imported by `apps/api/**` or `apps/frontend/**`.

### 8.1 Install (node-27, `nwm` user)

Live enablement of the retention unit was originally a §6.3 follow-up
(issue #856) and stayed deferred while the archive gates could still be
satisfied. **Operator decision 2026-08-14 (issue #1369): the timer is
enabled, running daily at 06:36 UTC** — the committed `OnCalendar` value is
unchanged — with the archive gate set to `disabled` under
[`docs/adr/0002-node27-timeseries-hot-cold-tiering.md`](../adr/0002-node27-timeseries-hot-cold-tiering.md)
Revision 2026-08-11. Step 3 below is therefore a real step now, not a
commented placeholder; run it only after the two manual receipts in §8.4
(dry-run, then a bounded enforce) have been reviewed.

1. Create the retention log directory (same shape as the compression
   sibling):

   ```
   mkdir -p ~/node27-timeseries-retention-logs
   ```

2. Put the env file in place and lock it down. The env file MUST be
   mode `0600` — the wrapper refuses otherwise
   (`ENV_FILE_MODE_UNSAFE`).

   **First-time install only** — run the `cp` ONLY when
   `/home/nwm/NWM/infra/env/node27-timeseries-retention.env` does not exist
   yet:

   ```
   test -e /home/nwm/NWM/infra/env/node27-timeseries-retention.env \
     || cp /home/nwm/NWM/infra/env/node27-timeseries-retention.example \
           /home/nwm/NWM/infra/env/node27-timeseries-retention.env
   chmod 0600 /home/nwm/NWM/infra/env/node27-timeseries-retention.env
   ```

   **If that env file already exists — and it DOES on node-27 — edit it in
   place; do not re-copy the example.** The example ships
   `NODE27_TIMESERIES_RETENTION_WINDOW_DAYS=30` uncommented (the code
   default), and node-27 runs `30` too (both since 2026-11-09, #3106 — see
   this runbook's opening policy banner), so a re-copy no longer moves the
   window; it still overwrites the box's `DATABASE_URL`, enforce toggle and
   any lock-path override. A narrower window means extra days of data become
   deletion candidates — irreversibly, with no refusal to catch it once the
   archive gate is `disabled`. Verify the value after ANY edit and treat any
   value other than `30` as a stop-the-bringup event:

   ```
   grep -n NODE27_TIMESERIES_RETENTION_WINDOW_DAYS \
     /home/nwm/NWM/infra/env/node27-timeseries-retention.env
   ```

   Fill in `DATABASE_URL` with a writer role (retention runs `drop_chunks`
   DDL). Do NOT share the audit env's `nhms_display_ro` role — retention
   requires DML privileges.

   **Comment out `NODE27_TIMESERIES_RETENTION_RECEIPT_PATH` in the deployed
   env file — that line is SET there today, so "leave it unset" would be a
   no-op instruction.** The `.example` shipped that assignment UNCOMMENTED
   until 2026-08-14 and the deployed copy was made from that older template;
   the operator must actively comment the line out. Once it is commented the
   wrapper substitutes a per-tick timestamped `retention-<UTC>.json` under the
   log root, whereas a fixed path makes every daily tick atomically overwrite
   the previous receipt and destroys the per-tick audit trail of irreversible
   deletions. Verify — this grep MUST print nothing (exit 1):

   ```
   grep -n '^NODE27_TIMESERIES_RETENTION_RECEIPT_PATH=' \
     /home/nwm/NWM/infra/env/node27-timeseries-retention.env
   ```

   Keep both anchors. The leading `^` and the trailing `=` are what make the
   check discriminating: an unanchored
   `grep NODE27_TIMESERIES_RETENTION_RECEIPT_PATH` still matches the commented
   line (and the comment prose around it), so it prints hits either way and
   proves nothing. Any output from the anchored form means the variable is
   still live — fix it before enabling the timer. Manual direct-`python` runs
   consequently MUST pass an explicit `--receipt-path` (§8.4 step 2).

   Set the archive gate in the same edit:
   `NODE27_TIMESERIES_RETENTION_ARCHIVE_GATE=disabled`. Since #1370 that is
   the only value the runner accepts — unset, empty, `enabled` or anything
   else refuses with `RETENTION_CONFIG_INVALID`, exit 2, and no receipt, on
   every tick. Setting it acknowledges that chunks are deleted with no
   archive backstop and no restore lane; read the danger block in the
   `.example` first.

3. Register the two units and enable the timer (per the 2026-08-14 operator
   decision; do this AFTER the §8.4 manual dry-run + bounded enforce
   receipts):

   ```
   systemctl --user daemon-reload
   systemctl --user enable --now nhms-node27-timeseries-retention.timer
   systemctl --user list-timers | grep nhms-node27-timeseries-retention
   ```

   The service and timer files are installed under
   `~/.config/systemd/user/` from the checked-in
   `infra/systemd/nhms-node27-timeseries-retention.{service,timer}`. The
   cadence stays `OnCalendar=*-*-* 06:36:00 UTC` — do not retune it here;
   that rationale came from the historical paired compression+cold budget.
   R2 must preserve safe ordinary-maintenance ordering when removing cold;
   R5 separately authorizes effective deployment. This is not cold activation.

   **The timer lane obeys ONLY the env file's
   `NODE27_TIMESERIES_RETENTION_ENFORCE` value**: every tick starts a fresh
   process that sources that file, so CLI flags and shell-prefixed env vars
   typed in any manual session have zero effect on timer ticks. Once
   `NODE27_TIMESERIES_RETENTION_ENFORCE=1` is resident in the env file, every
   scheduled firing enforces — there is no per-session way to hold it back
   short of editing that file or disabling the timer.

4. Verify the per-tick receipt rotation once a SECOND tick has run — wait for
   the next 06:36 UTC firing, or force one with
   `systemctl --user start nhms-node27-timeseries-retention.service`
   (**that forced start is a real enforcing tick: with `ENFORCE=1` resident in
   the env file it irreversibly drops up to
   `NODE27_TIMESERIES_RETENTION_PER_TICK_BOUND` chunks, same as a scheduled
   firing — it is not a no-op probe**). Two distinctly timestamped
   WRAPPER-generated receipts MUST coexist in the log root.

   Match only the wrapper's own filenames: it writes
   `retention-<UTC>.json` with `<UTC>` = `%Y%m%dT%H%M%SZ`, so the glob below
   pins the leading `2` of the year. The manual §8.4 receipts
   (`retention-dryrun-<UTC>.json`, `retention-enforce-<UTC>.json`) never count
   toward the two and deliberately do not match — a bare `retention-*.json`
   glob would be satisfied by those two alone, before the timer has ticked
   even once, and the check could never fail.

   ```
   ls -l ~/node27-timeseries-retention-logs/retention-2*.json
   ```

   Read the listing in three states:

   - **Two or more distinctly timestamped matches → PASS.** Rotation works:
     each wrapper tick kept its own receipt.
   - **Exactly one match → NOT a pass.** One wrapper tick has produced a
     receipt; either the second tick has not happened yet, or it happened and
     did not add a file.
   - **Zero matches → NOT a pass.** No wrapper-named receipt exists at all —
     which is also the visible signature of the fixed-path regression below,
     since a pinned path is conventionally `retention-manual.json`-style and
     does not match `retention-2*`.

   Before concluding "rotation is broken" from either non-pass state, rule out
   the two diagnosable causes, in this order:

   1. **The receipt-path variable is still set** (step 2 skipped): every tick
      atomically overwrites the one fixed file, so the per-tick audit trail is
      gone. Check with the anchored grep, which must print nothing:

      ```
      grep -n '^NODE27_TIMESERIES_RETENTION_RECEIPT_PATH=' \
        /home/nwm/NWM/infra/env/node27-timeseries-retention.env
      ```

      Any hit: comment the line out per step 2, then wait for / force another
      tick and re-check.
   2. **Fewer than two receipt-producing wrapper ticks have run yet.**
      `LAST` from `systemctl --user list-timers` names only the MOST RECENT
      firing, so it can never tell you HOW MANY ticks ran — count them
      directly. The wrapper appends exactly one
      `node27-timeseries-retention: start summary=` line per tick to the
      cumulative `retention.log`
      (`scripts/node27_timeseries_retention_once.sh:143`; the bracket pairs
      are described in §8.6 item 5), and manual wrapper invocations are
      counted the same way as timer firings:

      ```
      grep -c 'node27-timeseries-retention: start summary=' \
        ~/node27-timeseries-retention-logs/retention.log
      ```

      Not every counted tick wrote a receipt, and one class of firing never
      enters the count at all: a firing that lost the lock logs
      `previous wrapper still active, skipping tick` with no `start` line.
      From the counted brackets, subtract any `start` with no matching
      `done rc=` (still in flight, or died mid-tick) and any `done rc=2`
      bracket (the `RETENTION_CONFIG_INVALID` refusal, which publishes no
      receipt). If `retention.log` has been rotated or truncated away, fall
      back to `journalctl --user -u nhms-node27-timeseries-retention.service`,
      which carries one invocation record per run of THAT UNIT — timer
      firings plus `systemctl --user start` forced starts; a wrapper run
      launched straight from a shell is not journalled under the unit.

      With that corrected TICK count below two, the receipt count is simply
      premature, not broken: wait for the next firing or force one (with the
      enforcing-tick caveat above) before reading anything into the receipt
      count. With the tick count at two or more, `LAST` is still useful
      as a SECONDARY signal — a `LAST` newer than the newest
      `retention-2*.json` (compare against that receipt's `generated_at`)
      means the latest tick wrote nothing, which points back at rule-out 1 or
      at an `rc=2` refusal rather than at prematurity.

   Only with the rule-out 1 grep clean AND at least two receipt-producing
   wrapper ticks counted in `retention.log` does a `retention-2*.json` count
   below two indicate a real rotation defect.

#### Current bringup state (verified 2026-08-01, superseded 2026-08-14)

Historical posture, kept because the receipts committed under
`docs/runbooks/receipts/.../timeseries-retention/` that predate 2026-08-14
were produced under it:

- `nhms-node27-timeseries-retention.timer` was `disabled` and `inactive` —
  step 3's `enable --now` line was commented out in reality, not just in
  this runbook.
- Live `/home/nwm/NWM/infra/env/node27-timeseries-retention.env` set
  `NODE27_TIMESERIES_RETENTION_ENFORCE=0` (grep the key; that file is
  gitignored and its line numbers drift).

That was the #1071 Step B posture: refusal tests and dry-runs only, with no
unattended `drop_chunks`, gated on the completeness + drill receipts covering
the window.

**Superseding decision (2026-08-14, issue #1369):** the archive lane is
retired, so the gate is switched to `disabled` and the timer is enabled at
its committed 06:36 UTC cadence. The bringup order is fixed: set the env
mode with `ENFORCE=0` → manual dry-run receipt → **blast-radius inventory
(the query below) over the full backlog**, reviewed against the LIVE
`NODE27_TIMESERIES_RETENTION_WINDOW_DAYS` → `ENFORCE=1`
manual tick (≤ per-tick bound) → `enable --now` the timer → capture
`list-timers` → after the second tick confirm two distinctly timestamped
receipts coexist (step 4). That bringup ran on 2026-08-14: the timer is
enabled at the then-live 05:15 UTC daily cadence (historical; the committed
unit is now 06:36 UTC), the whole 6-chunk backlog was ground down (5
candidates in the first enforce plus the 1 deferred remainder in the next
tick, leaving `deferred_remainder: []`), and its four live receipts are
committed under
`docs/runbooks/receipts/tier-node27-timeseries-storage/timeseries-retention/`
(`retention-dryrun-20260814T095619Z.json`,
`retention-enforce-20260814T095746Z.json`,
`retention-20260814T095802Z.json`, `retention-20260814T095832Z.json`). The
box remains the authority on the timer's present state — re-verify with
`systemctl --user list-timers` before quoting it. Rolling back can only mean
stopping FURTHER deletion — set `NODE27_TIMESERIES_RETENTION_ENFORCE=0` and/or
disable the timer (never delete the archive-gate line; since #1370 that just
makes every tick refuse — see `## Rollback`). Chunks already dropped are gone
for good.

#### Blast-radius inventory (bringup step 2, before `ENFORCE=1`)

The dry-run receipt names chunks and nothing else: `candidate_chunks[]` and
`deferred_remainder[]` are bare `<chunk_schema>.<chunk_name>` strings, so
neither the owning hypertable, the time range, nor the bytes at stake are
readable from the receipt. Resolve them with the read-only catalog query
below before any `ENFORCE=1` tick. It re-uses the runner's own selection
predicate — the same two target hypertables and the same non-strict
`range_end <= cutoff` (H7) — anchored on the `cutoff` the dry-run receipt
recorded, so its rows are exactly
`candidate_chunks[] ∪ deferred_remainder[]`. Nothing narrows the runner's
side any more: the completeness-bounds intersection that used to shrink it
went away with the archive gate (#1370).

```
set -a; source /home/nwm/NWM/infra/env/node27-timeseries-retention.env; set +a
# DRYRUN_RECEIPT = the timestamped path passed to --receipt-path in §8.4
# step 2. Do NOT reach for $NODE27_TIMESERIES_RETENTION_RECEIPT_PATH: that line
# is commented out in the deployed env file (§8.1 step 2), so the var expands
# to nothing — and if it does expand, step 2 was skipped and the path names a
# single repeatedly-overwritten file, not this dry-run's receipt.
DRYRUN_RECEIPT=/home/nwm/node27-timeseries-retention-logs/retention-dryrun-<UTC>.json
CUTOFF="$(jq -r '.cutoff // empty' "$DRYRUN_RECEIPT")"
: "${CUTOFF:?dry-run receipt carries no cutoff — re-run the dry-run first}"

docker exec nhms-db psql -U nhms -d nhms -P pager=off -c "
  WITH sized AS (
      SELECT chunk_schema, chunk_name, total_bytes
        FROM chunks_detailed_size('hydro.river_timeseries')
      UNION ALL
      SELECT chunk_schema, chunk_name, total_bytes
        FROM chunks_detailed_size('met.forcing_station_timeseries')
  ), backlog AS (
      SELECT format('%s.%s', c.chunk_schema, c.chunk_name) AS chunk,
             format('%s.%s', c.hypertable_schema, c.hypertable_name) AS hypertable,
             c.range_start, c.range_end, c.is_compressed,
             COALESCE(s.total_bytes, 0)::bigint AS total_bytes
        FROM timescaledb_information.chunks c
        LEFT JOIN sized s
          ON s.chunk_schema = c.chunk_schema
         AND s.chunk_name = c.chunk_name
       WHERE (c.hypertable_schema, c.hypertable_name) IN
             (('hydro','river_timeseries'), ('met','forcing_station_timeseries'))
         AND c.range_end <= '${CUTOFF}'::timestamptz
  )
  SELECT chunk, hypertable, range_start, range_end, is_compressed,
         total_bytes, pg_size_pretty(total_bytes) AS size
    FROM backlog
  UNION ALL
  SELECT format('TOTAL: %s chunks', count(*)), NULL::text,
         NULL::timestamptz, NULL::timestamptz, NULL::boolean,
         sum(total_bytes)::bigint, pg_size_pretty(sum(total_bytes))
    FROM backlog
   ORDER BY range_end NULLS LAST, chunk;"
```

Notes on reading it: `chunks_detailed_size(<hypertable>)` is the same public
TimescaleDB function the runner uses for `freed_bytes` (H4), so its
`total_bytes` includes a compressed chunk's compressed sibling and indexes —
the `is_compressed` column is there so a large compressed chunk is not
mistaken for a small one. The `LEFT JOIN` plus `COALESCE(...,0)` mirrors the
runner's own coercion: a chunk the size function does not report shows `0`
bytes rather than dropping out of the listing. The trailing `TOTAL:` row is
the whole backlog, not this tick's cut.

**Record in the PR evidence BEFORE `enable --now`:** the full backlog count
(`candidate_chunks[]` + `deferred_remainder[]`, which equals the `TOTAL:`
row's chunk count) and the query's estimated total bytes. Enabling the timer
does not authorize only the first cut — it authorizes grinding the ENTIRE
backlog away at up to `NODE27_TIMESERIES_RETENTION_PER_TICK_BOUND` chunks per
daily tick (5 in the shipped env), unattended, with no archive backstop and
no restore lane. The per-tick bound paces the deletion; it does not bound it.

Cross-check the cutoff itself before trusting the listing: the query inherits
the receipt's `cutoff` (= watermark − window), so a mis-set window silently
widens every row here. Confirm the receipt's `window_days` equals the LIVE
`NODE27_TIMESERIES_RETENTION_WINDOW_DAYS` in the env file — read it, never
type a remembered number (§8.1 step 2 shows the grep; node-27 runs 30 d since
2026-11-09, #3106) — and that the receipt's `reference_time` is the display
watermark, not a wall clock. Note also that boundary-partial chunks are
listed like any other candidate: nothing defers them (§8.5).

### 8.2 Wire-format codes

The runner emits structured refusal reasons on `outcome=refused`. Codes are
byte-identical across four surfaces: code
(`scripts/node27_timeseries_retention.py` `WIRE_CODES` frozenset), this
runbook §8.2, the unit tests, and the #855 design fixture
(`openspec/changes/tier-node27-timeseries-storage/design.md`) — the
forward-walk test reads that fixture too. Any addition / rename MUST land in
all four surfaces in the same commit. Retirement is the one asymmetry:
retired codes are NOT removed from the fixture. They stay there verbatim as
frozen history and are absorbed into the reverse walk's allowlist instead.

Historical note (#1370): the thirteen archive-family codes — five
completeness-receipt codes and eight drill codes — were retired together with
the `enabled` archive-gate mode and are no longer members of `WIRE_CODES`. No
current tick can emit one. They survive verbatim in the frozen #855 design
fixture and in receipts published before 2026-08-14; read such a receipt as
history. The four codes below are the runner's own and are the complete
current set.

- `RETENTION_CONFIG_INVALID` — absolute-path / positive-int / env-parse
  failure before any DB call, including an archive-gate value that is
  anything other than `disabled` (§8.4 step 3). Emitted to stderr as a single
  JSON line
  `{status: "failed", code: "RETENTION_CONFIG_INVALID", reason: <detail>}`;
  the runner exits with code 2 and NEVER publishes a file receipt (the
  receipt path itself may be part of what failed to parse). Because no
  receipt exists, there is no `archive_gate` record of such a tick — a unit
  that refuses this way every tick leaves evidence only in the journal and in
  `retention.log`'s `done rc=2` brackets (§8.6 item 5).
- `RETENTION_CONCURRENT_INVOCATION` — non-blocking `fcntl.flock` on
  `/tmp/nhms-node27-timeseries-retention.lock` is already held. Receipt
  published, exit code 1.
- `RETENTION_DROP_FAILED` — per-chunk `drop_chunks` raised. Suffix
  `:<hypertable_schema>.<chunk_name>: [lock-contention(<pgcode>): ]<error>`.
  The prefix through the chunk name is byte-unchanged, and since #1664 a
  **lock-contention classification segment** may sit between that prefix and
  the error text (see §8.2.2 — it is present only for SQLSTATE `55P03` /
  `40P01`, absent for every other failure). `<error>` is credential-redacted
  driver text: DSN / password material and libpq `user "<name>"` /
  `role "<name>"` echoes are replaced by `***`, while the host/port echo is
  deliberately PRESERVED (diagnosability trade-off, #1213). Redaction is
  total and never raises — the redaction helper imports `psycopg2` at
  module scope, so in a driver-less window (venv rebuild, broken
  `psycopg2` wheel) that import itself fails and the tail degrades to the
  literal `<error text withheld: redaction unavailable (<Type>)>`, where
  `<Type>` is the ORIGINAL exception's class name (#1216). Whole tick
  refuses (H5 fail-closed); subsequent chunks NOT attempted.
- `RETENTION_UNCAUGHT_ERROR` — catch-all top-level exception. Receipt
  carries `refusal_reason = "RETENTION_UNCAUGHT_ERROR:<ClassName>: <str(exc)>"`.
  Wire code and `<ClassName>` are byte-unchanged; `<str(exc)>` crosses the
  same redaction chokepoint as above (this is the path a psycopg2
  DSN-parse failure takes, and that exception echoes the whole conninfo,
  password included), so the tail is either credential-redacted driver
  text or, in the same driver-less window, the literal
  `<error text withheld: redaction unavailable (<Type>)>`.

There is no refusal-code priority chain any more. The four codes are raised by
disjoint phases — config parse, lock acquisition, per-chunk drop, top-level
catch-all — so at most one is reachable per tick, and the thirteen-code
ordering the archive gates needed went away with them (#1370). The three
receipt-publishing codes each record the `archive_gate` mode in force at the
moment of refusal (§8.5); `RETENTION_CONFIG_INVALID` cannot, because it
precedes the receipt.

#### 8.2.1 Non-code stderr diagnostics

Not every stderr line is a wire code. The runner also emits **warning**
lines that never reach the receipt and are not members of the `WIRE_CODES`
frozenset:

- `{"chunk": "<chunk_schema>.<chunk_name>", "error": "<redacted text>",
  "warning": "freed_bytes measurement failed; recording 0"}` — the
  pre-drop size measurement for that ONE chunk RAISED (lock wait hitting the
  60 s statement timeout, catalog error, connection failure, an uncoercible
  `total_bytes` value). The runner records `freed_bytes: 0` for that chunk,
  keeps measuring the remaining chunks on fresh connections, and **still
  drops** — the tick is not refused and the exit code is unaffected. Grep
  literal: `freed_bytes measurement failed`. The `error` text is
  credential-redacted (DSN password and libpq role name are scrubbed)
  because the wrapper captures stderr into `retention.log`. Post-#1216 it
  crosses the SAME total chokepoint as the two refusal reasons in §8.2, so
  in a driver-less window the `error` value is not driver text at all but
  the literal `<error text withheld: redaction unavailable (<Type>)>` —
  the warning line, and the best-effort `0` it explains, are emitted
  either way.
- NOT every best-effort `0` produces a line here. A measurement that
  returns NO ROW, or a NULL `total_bytes`, is coerced to `0` **silently** —
  no warning is emitted at all (design D2 coercion path). §8.6 item 5
  depends on this asymmetry: an absent grep hit does NOT prove the `0` was
  measured.

#### 8.2.2 Lock-contention classification + the drop-phase lock budget (#1664)

Two changes landed together for issue #1664; read them as one mechanism.

**(a) `NODE27_TIMESERIES_RETENTION_LOCK_TIMEOUT_MS`** — the drop session now
executes `SET lock_timeout = <value>` alongside its existing
`SET statement_timeout = 300000`, both before `drop_chunks`. Default
**240000** ms; documented (commented, i.e. the default applies) in
`infra/env/node27-timeseries-retention.example`. The value must be an integer
**strictly greater than 0 and strictly less than 300000**
(`_DROP_TIMEOUT_MS`); `0`, a negative number, `300000` itself, anything above
it, or a non-integer aborts the tick with `RETENTION_CONFIG_INVALID`, exit 2,
no receipt, **no DB connection**. An empty assignment means "unset" and takes
the default. Enumeration and per-chunk measurement are untouched — they keep
the 60 s `_QUERY_TIMEOUT_MS` and get no lock budget at all.

Why 240 s and not the 2–5 s that "just fail fast" intuition suggests. A
successful 08-19 tick spent **~182 s** of wall clock that its 0.638 GB of
delete work does not explain (08-17 / 08-20 freed ~11 GB in 23 s / 1 s). Read
that number carefully: it is the wrapper's `elapsed_sec`, which brackets the
whole Python invocation — watermark, enumeration, and the per-chunk
measurement all sit inside it and none of them is lock-bounded — so it
**cannot** be attributed to the drop session, let alone to a single lock
acquisition. The choice therefore rests on the other two grounds: the costs are
asymmetric (this is the only lane with delete authority; nothing waits on its
wall clock — `TimeoutStartSec=0`, no `timeout(1)` in the wrapper, next tick
24 h later), and the 60 s gap between 240 s and 300 s keeps the two walls
distinguishable. The per-chunk drop timing (§8.6 item 6) exists to replace that
inference with a measurement — tune from it, not from `elapsed_sec`.

**(b) The classification segment.** A drop failure whose driver SQLSTATE is
`55P03` (lock not available) or `40P01` (deadlock detected) renders as:

```
RETENTION_DROP_FAILED:hydro._hyper_3_32_chunk: lock-contention(55P03): canceling statement due to lock timeout
RETENTION_DROP_FAILED:met._hyper_1_70_chunk: lock-contention(40P01): deadlock detected...
```

Any other failure — including the generic statement timeout `57014` — keeps
the pre-#1664 shape with **no** segment at all. Classification is
default-deny on the SQLSTATE alone (no message-text matching), so an
exception that carries no code is never classified. Operator greps:
`lock-contention(` for "blocked by a concurrent writer",
`RETENTION_DROP_FAILED:` (unchanged) for every drop failure.

**What this bound buys, and what it does NOT — read before tuning it.**
It buys a *bounded* wait and *attribution certainty*: contention now signs its
own name instead of hiding inside a `57014` that is indistinguishable from
"the delete itself was slow". It does **not** buy fewer failures. Three hard
edges:

1. **It does not eliminate `40P01`.** The server's deadlock detector aborts
   one side of a cycle as soon as it sees one, regardless of any
   `lock_timeout`. The 2026-08-18 failure shape (retention's `drop_chunks` on
   `met.forcing_station_timeseries` vs an autopipe
   `INSERT INTO met.forcing_version`) can still occur exactly as before.
2. **It is per-acquisition, not cumulative.** One `drop_chunks` call takes
   several locks in sequence; each may wait < 240 s and the statement can
   still exhaust its 300 s budget and come back as `57014`. So this raises
   attribution certainty substantially — it does not guarantee it.
3. **It reclaims nothing extra.** No chunk that could not be dropped before
   becomes droppable. Only the *shape* of the failure changes (earlier,
   signed), not its *frequency*.

Consequence, stated plainly: **`exit 1` will not go to zero.** The steady
state this lane is designed for is "bounded failure, visible failure, next-day
idempotent self-heal" — re-entering a drop has no side effect, so the next
13:15 CST tick simply retries the same chunk. Any statement that adding
`lock_timeout` stops the failures is wrong.

**Unverified (registered honestly).** The 2026-08-21 failure waited on a
TimescaleDB catalog *tuple* lock (server log: `while locking tuple (0,18) in
relation "dimension_slice"`). Whether PostgreSQL's `lock_timeout` covers that
class of wait is **not** established by offline evidence in this change; only
the next real contention event can answer it. If a future refusal shows
`57014` with a `dimension_slice` CONTEXT again despite the bound, that is the
answer — record it here rather than lowering the budget reflexively.

### 8.3 Metadata-table exemption + row-count invariant

The runner targets EXACTLY two hypertables (spec §Window and mechanism):

- `hydro.river_timeseries`
- `met.forcing_station_timeseries`

Metadata / coverage tables are NEVER retention targets:

- `hydro.hydro_run`
- `hydro.run_display_coverage`
- `met.forcing_version`
- `hydro.state_snapshot` (or wherever the state snapshot table currently
  lives)
- QC / lineage tables

Two guardrails enforce this:

1. **Structural**: `drop_chunks` only accepts hypertables; metadata
   tables are regular Postgres tables and cannot be dropped by
   `drop_chunks`. The runner's SQL literal restricts the tuple filter to
   the two D3 hypertables.
2. **Row-count invariant** (§6.1 test row 4): after every enforce tick,
   the row counts of the metadata / coverage tables MUST be unchanged.
   §6.3 embeds a pre/post row-count check in the live receipt review.

### 8.4 How to run

```
# 1. Prime env (once per node-27, then owned by operators).
# FIRST-TIME INSTALL ONLY — the `cp` is guarded, exactly as in §8.1 step 2.
# On node-27 the env file ALREADY EXISTS: edit it in place, never re-copy the
# example over it. The example and the box both run
# NODE27_TIMESERIES_RETENTION_WINDOW_DAYS=30 since 2026-11-09 (#3106), but an
# overwrite still clobbers the box's DATABASE_URL / enforce / lock settings,
# and any narrower window turns more data into deletion candidates —
# irreversibly, and nothing is left that could refuse the drop. Re-grep the
# window after ANY edit (§8.1 step 2) and treat any value other than 30 as a
# stop-the-work event.
test -e /home/nwm/NWM/infra/env/node27-timeseries-retention.env \
  || cp /home/nwm/NWM/infra/env/node27-timeseries-retention.example \
        /home/nwm/NWM/infra/env/node27-timeseries-retention.env
chmod 0600 /home/nwm/NWM/infra/env/node27-timeseries-retention.env
# Fill DATABASE_URL (writer role) and (optionally) the lock path override.
# The SAME edit must carry NODE27_TIMESERIES_RETENTION_ARCHIVE_GATE=disabled —
# see step 3; without it every run refuses.
# COMMENT OUT NODE27_TIMESERIES_RETENTION_RECEIPT_PATH — on node-27 that line
# is currently SET (the example shipped it uncommented until 2026-08-14), so it
# has to be actively commented, not merely "left" alone. Verify with
#   grep -n '^NODE27_TIMESERIES_RETENTION_RECEIPT_PATH=' <env file>
# expecting ZERO matches (keep the ^ and = anchors — an unanchored grep matches
# the commented line too and proves nothing). With it commented the wrapper
# writes a per-tick timestamped receipt and the audit trail of irreversible
# deletions survives; a fixed path is overwritten every tick.

# 2. First run MUST be dry-run — inspect candidate_chunks + deferred_remainder.
# The runner REQUIRES a receipt path; with the env var commented out (step
# 1) a manual run must pass --receipt-path explicitly, or it aborts with
# RETENTION_CONFIG_INVALID, exit 2, and no receipt. Use a timestamped filename
# so manual runs never clobber each other or a timer tick's receipt.
# Since #2355 an explicit --dry-run always wins over the env: with ENFORCE=1
# resident in the deployed env file — the steady state after the timer is
# enabled (§8.1 step 3) — `--dry-run` still resolves to dry-run and drops
# nothing, while a run with NO flag ENFORCES and irreversibly drops up to
# NODE27_TIMESERIES_RETENTION_PER_TICK_BOUND chunks. The
# NODE27_TIMESERIES_RETENTION_ENFORCE=0 prefix below is kept as belt and
# braces, and it is REQUIRED on a checkout older than #2355, where the flag
# was never read (2026-09-19: a sourced ENFORCE=1 turned `--dry-run` into a
# real drop). The inline assignment comes AFTER the `source`, so it wins.
set -a; source /home/nwm/NWM/infra/env/node27-timeseries-retention.env; set +a
DRYRUN_RECEIPT="$HOME/node27-timeseries-retention-logs/retention-dryrun-$(date -u +%Y%m%dT%H%M%SZ).json"
NODE27_TIMESERIES_RETENTION_ENFORCE=0 \
  uv run python scripts/node27_timeseries_retention.py --dry-run \
    --receipt-path "$DRYRUN_RECEIPT"
jq . "$DRYRUN_RECEIPT"

# 3. When ready to enforce, flip the env flag (or pass --enforce).
# Enforce PRECONDITIONS — one branch only since #1370; the archive gate is the
# first of them.
#  - NODE27_TIMESERIES_RETENTION_ARCHIVE_GATE=disabled MUST be set in the env
#    file (or passed as --archive-gate disabled; the CLI wins). It is the ONLY
#    accepted value: unset, an empty assignment, `enabled`, or anything else
#    is RETENTION_CONFIG_INVALID, exit 2, no receipt. Setting it is an
#    acknowledgement, not a convenience — read the next two bullets before
#    typing it.
#  - Authorization: docs/adr/0002-node27-timeseries-hot-cold-tiering.md
#    Revision 2026-08-11 amends this ADR's core invariant — "no deletion
#    without archive receipt" no longer holds, because the archive lane is
#    permanently retired and the two receipts it produced can never be
#    produced again. Verbatim from that revision: "The change is deliberate
#    and auditable, not a silent bypass: the retention runner keeps its
#    fail-closed default and only skips the completeness/drill gates in an
#    explicit gate-disabled mode whose receipt records the mode and cites
#    this revision." (#1370 went one step further than the quoted text: the
#    `enabled` mode was removed outright, so the "fail-closed default" it
#    speaks of is itself history — the acknowledgement is now mandatory
#    rather than opt-in.)
#  - There is NO archive backstop: the drop is irreversible and no restore
#    lane exists. Review the dry-run's candidate_chunks against the LIVE
#    NODE27_TIMESERIES_RETENTION_WINDOW_DAYS before enforcing, and keep the
#    first enforce inside the per-tick bound. Resolve each candidate's owning
#    hypertable, time range and bytes with the §8.1 blast-radius inventory
#    query FIRST — candidate_chunks[] is bare chunk names and carries none of
#    those three.
#  - Consequences to expect in the receipt: archive_gate.mode="disabled"
#    with the pinned adr_reference, salvage_backed_windows=[], and
#    boundary-partial chunks appearing as candidates rather than deferred
#    (§8.5).
# Either export NODE27_TIMESERIES_RETENTION_ENFORCE=1 in the env file or
# pass --enforce on the CLI. Same receipt-path rule as step 2: pass an explicit
# timestamped --receipt-path, because that env var stays commented out.
ENFORCE_RECEIPT="$HOME/node27-timeseries-retention-logs/retention-enforce-$(date -u +%Y%m%dT%H%M%SZ).json"
uv run python scripts/node27_timeseries_retention.py --enforce \
  --receipt-path "$ENFORCE_RECEIPT"
```

Exit codes: `0` = dry-run / enforced (both are "success" outcomes; the
receipt carries the outcome). `1` = refused (per-chunk drop failure,
concurrent invocation, uncaught error — see §8.6). `2` = config refusal
(missing / non-absolute / non-positive env, or an archive-gate value other
than `disabled`; no receipt written).

### 8.5 Reading the receipt

Receipts match `schemas/timeseries_retention_receipt.schema.json`
(schema `oneOf` — exactly one of `dry-run` / `refused` / `enforced`).

**Read `archive_gate` first — it records the authorization the tick ran
under.** Since schema `1.1` (#1369) every receipt, on all three outcome
branches, carries it, and since #1370 a live tick can only ever write one
shape:

- `archive_gate.mode = "disabled"` plus `adr_reference =
  "docs/adr/0002-node27-timeseries-hot-cold-tiering.md Revision 2026-08-11"`
  — the archive gates are skipped under that authorization. The reference
  string is a schema `const`, so a receipt cannot cite a vaguer source.

Exactly one historical shape exists on disk and is never rewritten: receipts
declaring `schema_version = "1.0"` with no `archive_gate` field at all
(pre-#1369, produced under the hard gate). Node-27 went straight from that
`1.0` shape to `1.1` with `mode = "disabled"`, so no receipt with
`archive_gate.mode = "enabled"` was ever produced — the schema enum still
admits that value, but nothing on disk carries it and the runner cannot
write it, because `NODE27_TIMESERIES_RETENTION_ARCHIVE_GATE` must read
`disabled` and any other value refuses with `RETENTION_CONFIG_INVALID`
before a receipt exists.

- `outcome=dry-run`: `mode=dry-run`; `candidate_chunks[]` lists chunks
  that WOULD be dropped up to the per-tick bound; `deferred_remainder[]`
  lists the chunks beyond that bound — and nothing else. **A boundary-partial
  chunk — one whose physical range starts before the drop window — is
  NOT deferred**: with no completeness receipt there are no coverage bounds
  and no "partially covered" notion, so such chunks sit in `candidate_chunks[]`
  like any other and will be dropped. That is the deliberate, documented
  widening of the delete surface that comes with
  `NODE27_TIMESERIES_RETENTION_ARCHIVE_GATE=disabled`. Dry-run vs enforce is
  resolved in this order (#2355): an explicit `--dry-run` is dry-run whatever
  `NODE27_TIMESERIES_RETENTION_ENFORCE` says; else `--enforce` enforces; else
  the env variable decides (§8.4 step 2). Before #2355 `--dry-run` was never
  read and could not hold back an env that said enforce — a receipt from a
  pre-#2355 checkout must be read with that in mind. With no archive gates
  left to evaluate, a dry-run
  ends either as `dry-run` or as one of the runner's own refusals.
- `outcome=refused`: `mode=enforce`; `refusal_reason` is one of the four
  codes in §8.2. Nothing was dropped this tick. A `refused` receipt can be
  emitted by a `--dry-run` invocation too — the mode field always reads
  `enforce` because the schema pins that pairing. The receipt carries
  `archive_gate` as well, so the audit trail records the mode in force at the
  moment of refusal.
- `outcome=enforced`: `mode=enforce`; `dropped_chunks[]` records each
  dropped chunk with its pre-drop `freed_bytes` (H4 — measured BEFORE
  `drop_chunks`); `deferred_remainder[]` records the beyond-bound
  chunks; `salvage_backed_windows[]` is always `[]` — see
  [§8.7](#87-salvage-backed-windows) for what that empty list means.

### 8.6 Recovery (post-fault operator playbook)

1. **Stuck lock (`RETENTION_CONCURRENT_INVOCATION`).** Confirm no live
   retention run is active (`ps -ef | grep node27_timeseries_retention`),
   then remove the lock file:

   ```
   rm -f /tmp/nhms-node27-timeseries-retention.lock
   ```

   The lock path is byte-identical with the runner's
   `_default_lock_path()` and `infra/env/node27-timeseries-retention.example`.
2. **Per-chunk drop failure (`RETENTION_DROP_FAILED`).** The whole tick
   refuses fail-closed (H5) — no schema `partial` outcome exists.
   **Chunks that dropped successfully before the failure are NOT
   enumerated in the receipt** (schema `oneOf` forbids `dropped_chunks`
   on refused); those chunks are already gone. To reconstruct what
   actually happened, cross-reference the wrapper's `retention.log`
   (per-chunk drop timings printed to stderr — grep literal
   `per-chunk drop timing`, item 6 below) with the current
   `timescaledb_information.chunks` state before re-running enforce. If the
   refusal came from a manual direct-`python` run there is no `retention.log`
   entry to cross-reference (item 5's scope note) — use that terminal's stderr
   and the catalog state instead.
   Inspect the offending chunk (the refusal_reason suffix names it
   `<hypertable_schema>.<chunk_name>`). What follows the chunk name is
   EITHER the redacted cause directly, OR — since #1664, and only for
   SQLSTATE `55P03` / `40P01` — a `lock-contention(<pgcode>):` classification
   segment (with its trailing space) first, and the redacted cause after it
   (§8.2.2;
   that segment is a fixed ASCII literal generated locally and is not driver
   text). The cause text after that point is redacted (§8.2), so read it as
   an intent-preserving summary,
   not as verbatim driver output; and when it is the withheld literal
   `<error text withheld: redaction unavailable (<Type>)>` the cause is
   absent ENTIRELY — classify from `<Type>` plus the DB side (item 4
   applies first in that case). Common causes: statement timeout
   (5 min per chunk — `_DROP_TIMEOUT_MS = 300_000` in
   `scripts/node27_timeseries_retention.py`, set as `statement_timeout`
   around each `drop_chunks`; there is no PROCESS-level wall on this lane
   — `node27_timeseries_retention_once.sh` wraps nothing in `timeout` and
   the systemd unit sets `TimeoutStartSec=0`, so a tick hung outside a
   statement is never killed for you. The only walls are statement-level:
   this 300 s per `drop_chunks`, plus the 60 s `_QUERY_TIMEOUT_MS` on
   catalog enumeration and per-chunk size measurement — see §8.2.1), active
   writer holding an incompatible lock, or a
   TimescaleDB catalog inconsistency. Re-run enforce after the operator
   has confirmed the DB is healthy. There is no automated retry loop —
   drops on healthy chunks should NOT proceed mid-failure without
   operator inspection.
3. **Config refusal (`RETENTION_CONFIG_INVALID`).** No receipt was
   written. Fix the env file per §8.4 and retry.
4. **Uncaught error (`RETENTION_UNCAUGHT_ERROR`).** The receipt carries
   the exception class + redacted message (§8.2). File a bug against #855
   (or the downstream owner if the class is from a shared helper). If the
   message is instead the literal
   `<error text withheld: redaction unavailable (<Type>)>`, the receipt
   carries the exception class ONLY and no message at all; that
   fingerprint points at a node-27 LOCAL environment failure (the
   redaction helper's `psycopg2` import failed), not at a runner defect.
   Check driver health FIRST:

   ```
   /home/nwm/NWM/.venv/bin/python -c "import psycopg2"
   ```

   If that import fails, rebuild the venv (`uv sync --all-extras --dev`)
   and re-run enforce; only file a bug against #855 once a healthy driver
   still reproduces the withheld tail.
5. **`freed_bytes: 0` in an `enforced` receipt.** A `0` is ambiguous in the
   receipt alone: the chunk may have been genuinely empty, or its
   measurement may have failed. Disambiguate from the wrapper log:

   ```
   grep 'freed_bytes measurement failed' /path/to/retention.log
   ```

   **Scope first — `retention.log` brackets exist ONLY for wrapper-driven
   ticks.** That is the timer lane plus any manual
   `scripts/node27_timeseries_retention_once.sh` invocation. A direct
   `uv run python scripts/node27_timeseries_retention.py` run (§8.4 steps 2-3)
   writes NO `retention.log` entry at all — not a start bracket, not a done
   bracket, not the measurement warning. Its only diagnostics are the invoking
   terminal's stderr and the receipt at the explicit `--receipt-path`. So if
   the receipt under investigation came from a manual direct-`python` run, the
   grep above has nothing to find and its silence carries zero information:
   read the terminal output you still have — that is the whole diagnostic.
   Do NOT re-run through the wrapper to manufacture a bracket. A wrapper
   invocation without `--dry-run` is a live enforcing tick: with
   `NODE27_TIMESERIES_RETENTION_ENFORCE=1` resident in the env file it
   irreversibly drops up to `NODE27_TIMESERIES_RETENTION_PER_TICK_BOUND`
   chunks, and a shell-prefixed `NODE27_TIMESERIES_RETENTION_ENFORCE=0` cannot
   hold it back because the wrapper re-sources the env file with `set -a`
   after the prefix applies (`scripts/node27_timeseries_retention_once.sh:52-58`),
   so the file's value wins. Only the forwarded `--dry-run` flag holds it back
   (#2355; on a checkout older than that fix, nothing does). Either way it would
   also mint a NEW receipt rather than
   diagnose the old one. The whole bracket procedure below applies to wrapper
   receipts only.

   Scope the match to THIS tick before reading anything into it.
   `retention.log` is cumulative — the wrapper appends every tick to the same
   file (`>>`) — so a bare `grep` also returns warnings from earlier runs.
   Each tick is bracketed in the log by the wrapper's own
   `node27-timeseries-retention: start summary=<receipt path>` and
   `node27-timeseries-retention: done rc=<rc> ... summary=<receipt path>`
   lines (`scripts/node27_timeseries_retention_once.sh:143,151`), each
   prefixed with a UTC ISO-8601 timestamp from the wrapper's `ts()`
   (`scripts/node27_timeseries_retention_once.sh:23`). Do NOT rely on the
   receipt path in those lines as the tick key. Under the required
   configuration `NODE27_TIMESERIES_RETENTION_RECEIPT_PATH` is commented out
   in the deployed env file (§8.1 step 2; the current
   `infra/env/node27-timeseries-retention.example` also ships it commented),
   so the wrapper substitutes a per-tick timestamped path and the paths do
   differ — but if the line is still set (it was uncommented in env files
   copied from the pre-2026-08-14 example) or anyone has pinned a fixed path
   against that guidance, every tick prints the same string and the path ALONE
   discriminates nothing. Correlate on
   time instead: pick the bracket whose `start summary=` timestamp and
   matching `done rc=` timestamp CONTAIN the receipt's `generated_at`
   (schema-required, `format: date-time`), and read only the lines between
   those two. Two kinds of bracket must be skipped because that tick wrote
   no receipt at all: a `start` with no matching `done rc=` (a tick still in
   flight, or a wrapper that died mid-tick), and a `done rc=2` tick — the
   config refusal of item 3, where `RETENTION_CONFIG_INVALID` publishes no
   receipt at all, so the path that bracket announced names either nothing
   or (under a pinned path) some earlier tick's file. Neither is the bracket
   to read; do NOT fall back to "the last
   bracket in the file". Then require the hit's `chunk` field to name a
   chunk that appears in THIS receipt's `dropped_chunks[]`. A hit outside
   that bracket belongs to an earlier tick and says nothing about this
   receipt's `0`.

   That second criterion does not close the refuse-then-retry window: a
   prior tick that warned about chunk X and then refused with
   `RETENTION_DROP_FAILED` (item 2) leaves a stale warning naming a chunk
   that THIS tick may genuinely measure as 0 and drop, so X can sit in this
   receipt's `dropped_chunks[]` while the only warning about it belongs to
   the earlier tick. Within THAT window the misread direction is
   conservative — it costs one extra reconciliation pass, never the reverse:
   a failed measurement is never read as a real `0`.

   An in-bracket hit names the chunk and the redacted cause (§8.2.1; on
   the withheld path the cause is withheld entirely and only the
   exception class survives) — the
   receipt's `freed_bytes` for that chunk is a best-effort 0, not a
   measurement. The chunk WAS dropped; only the reclaim accounting is
   degraded. Common cause of a hit: concurrent `compress_chunk` /
   `decompress_chunk` / manual replay holding an incompatible lock on the
   same hypertable until the 60 s statement timeout fires.

   No in-bracket hit does NOT prove the 0 was measured — for a wrapper tick
   (the only kind that has a bracket at all; see the scope note above) it
   leaves two possibilities:
   (a) a real measurement of a small or empty chunk, or (b) the
   silent-coercion path, where `chunks_detailed_size` returned no row or a
   NULL `total_bytes` and the runner recorded 0 without emitting any
   warning (design D2, §8.2.1). Narrowing (b): a chunk that fully vanished
   mid-tick normally also fails the drop phase and refuses the whole tick
   (`RETENTION_DROP_FAILED`, H5 fail-closed), so a silent 0 sitting inside
   an `enforced` receipt points at the NULL / no-row coercion, not at a
   disappeared chunk.

   No action is required unless the receipt's reclaim total is being
   reconciled against a `pg_database_size` delta.
6. **Per-chunk drop timings (#1664).** Every drop attempt — success AND
   failure — emits one sorted-key JSON line on stderr, which the wrapper
   captures into `retention.log`:

   ```
   grep 'per-chunk drop timing' ~/node27-timeseries-retention-logs/retention.log
   ```

   ```json
   {"chunk": "_timescaledb_internal._hyper_3_32_chunk", "diagnostic": "per-chunk drop timing", "elapsed_ms": 4187.226, "outcome": "dropped"}
   ```

   `chunk` is the chunk-schema-qualified name (the same key used in the
   receipt's `dropped_chunks[].name`, NOT the hypertable-qualified name the
   refusal reason uses). `outcome` is `dropped` or `failed`. The line carries
   **no error text** by design — the cause travels only through the redacted
   `refusal_reason` — so it has no credential surface and does not cross the
   redaction chokepoint. The same bracket-scoping rules as item 5 apply
   (`retention.log` is cumulative; direct-`python` runs write nothing to it).

   This is the measurement `NODE27_TIMESERIES_RETENTION_LOCK_TIMEOUT_MS`
   should be tuned from: an `elapsed_ms` close to the lock budget on a
   `lock-contention(55P03)` refusal means the wait was cut off by the bound;
   an `elapsed_ms` close to 300000 on a `57014` means the statement wall
   fired. Before #1664 no such line existed at all, although this section
   already told you to read them.

   This line is **not** the progress criterion of item 7. It carries no wire
   code by design, and it is emitted on the success path too — a healthy tick
   writes one per dropped chunk. Count item 7's anchor, not these.
7. **Refused tick — when to do nothing, and when to escalate (#1664/#1766).**

   The escalation criterion is **progress**, and any drop failure is zero
   progress, so it counts drop-phase refusals regardless of SQLSTATE:

   ```
   grep -c 'RETENTION_DROP_FAILED:' ~/node27-timeseries-retention-logs/retention.log
   ```

   The runner emits exactly **one** such line per refused tick (the per-tick
   stderr diagnostic, carrying the redacted `refusal_reason`), so the count is
   a tick tally. Scope it the same way item 5 does — `retention.log` is
   cumulative, so bracket the window you care about by `start summary=` /
   `done rc=` timestamps before counting, e.g. with `sed -n '/<start>/,$p'`.

   Before #1766 this criterion counted `lock-contention(` instead. That marker
   attaches **only** to SQLSTATE 55P03/40P01. The refused ticks this repo has
   forensics for — **2026-08-18 = `40P01`** and **2026-08-21 = `57014`**, the
   #1664 pair recorded in
   `openspec/changes/archive/2026-08-22-harden-node27-retention-lock-contention/`
   — both predate the marker, and the `57014` class (what the 08-21 refusal
   was, and what `lock_timeout` explicitly **cannot** eliminate — hard edge 2
   at `:3097-3100` above) never carries the marker at all. So the criterion
   read 0 while progress was 0. Do not go back to counting the classification.

   To see *which kind* of drop failure a counted tick was — a diagnostic aid,
   never the criterion:

   ```
   grep 'lock-contention(' ~/node27-timeseries-retention-logs/retention.log
   ```

   `RETENTION_CONCURRENT_INVOCATION` and `RETENTION_UNCAUGHT_ERROR` are
   deliberately **not** counted: the first means a previous tick is still
   working (progress, not the absence of it), and the second is a bug the
   `OnFailure=` alert already surfaces on its own.

   **A single lock-blocked refused tick is ACCEPTABLE and needs no human
   intervention.** Nothing was half-done: the drop either happened or did not,
   the tick refused fail-closed (H5) before attempting later chunks, and the
   next 13:15 CST tick re-selects the same chunk and retries. Re-entry is
   idempotent; do NOT force a manual enforce run to "catch up" (§8.4's
   warnings apply — a wrapper invocation is a live enforcing tick).

   **Escalate when the pattern, not the event, is wrong:** three or more
   CONSECUTIVE days of counted refusals, or four or more counted refused ticks
   within one week — counted by the command above, whatever their SQLSTATE.
   That means the retention lane is no longer making
   progress and the drop backlog is growing — check the candidate backlog and
   `pg_database_size` before deciding.

   What the forensics (#1664 Phase 0, node-27 receipts + PG server log)
   established about the counterparty, so it is not re-derived every time:

   - The opponent is the **autopipe ingest** timer
     (`~/.config/systemd/user/nhms-node27-autopipe.timer`,
     `OnUnitActiveSec=10min`, i.e. resident). There is **no schedule to move
     retention to** in order to avoid it.
   - The conflict surface is the **foreign keys**
     (`db/migrations/000005_met.sql:100,102` — `met.forcing_station_timeseries`
     references `met.forcing_version` and `met.met_station`) plus the
     **TimescaleDB catalog** (`dimension_slice`). `drop_chunks` dropping a
     chunk is a `DROP TABLE` and must take an `AccessExclusiveLock` on the
     FK-referenced plain tables.
   - The "compression window overruns into retention" hypothesis is
     **refuted**, by a natural control: 2026-08-19 had compression running
     04:25:00–05:28:53, fully overlapping the retention tick, and retention
     **succeeded**; the two failing days (08-18, 08-21) had no compression
     running at all. Do not re-open that hypothesis without new evidence, and
     do not add `Conflicts=` between the two lanes.
8. **Failure alerting (`OnFailure=`, #1664).** `nhms-node27-timeseries-retention.service`
   declares `OnFailure=nhms-node27-unit-failure-alert@%n.service`, so any
   non-zero exit activates the template unit
   `infra/systemd/nhms-node27-unit-failure-alert@.service`, which runs
   `scripts/node27_unit_failure_alert_once.sh` with the failed unit name.
   `%n` expands to the FULL unit name, so the live instance is
   `nhms-node27-unit-failure-alert@nhms-node27-timeseries-retention.service.service`
   — verify the INSTANCE, never the bare template.

   The handler is a dumb shell script: 30 journal lines of context, one
   message through the **frontier alert lane's existing channel**
   (`$NHMS_FRONTIER_SENDMAIL -t -i`, `NHMS_ALERT_EMAIL_TO` /
   `NHMS_ALERT_EMAIL_FROM` from `infra/env/node27-frontier-alert.env`). No
   second mail channel, no state file, no deduplication — a scheduled unit
   fails at most once per tick. Soft failures — `NHMS_ALERT_EMAIL_TO` or
   `NHMS_ALERT_EMAIL_FROM` unset, either of them carrying a CR/LF (rejected,
   never stripped — header injection), `NHMS_FRONTIER_SENDMAIL` unset or not
   executable — log a `reason=` token and **exit 0** so the alerter cannot pile
   a second failed unit on top of the one it is reporting; a transport that is
   present and rejects the message exits non-zero on purpose, because a
   silently broken alert lane is worse than a visible one. Neither
   `NHMS_ALERT_EMAIL_FROM` nor `NHMS_FRONTIER_SENDMAIL` has a default: the
   authenticated-SMTP shim refuses a From that is not the authenticated
   account, and node-27's `/usr/sbin/sendmail` accepts with exit 0 and then
   asynchronously bounces, so either default would manufacture a second failed
   unit or a "SENT" that never arrived.

   **The mail body carries `refusal_reason` (#1712).** The wrapper pipes the
   runner's combined output through `tee -a "$LOG_FILE" >&2`, so the same bytes
   land in `retention.log` **and** on the wrapper's stderr, and the unit's
   `StandardError=journal` publishes that stderr to the journal — which is
   exactly the 30 lines the handler quotes. A refused tick's mail therefore
   names the wire code and the redacted cause, not just "it failed".

   `RC` comes from `PIPESTATUS[0]`, i.e. the runner's status: a `tee` that
   fails (ENOSPC on the log volume) cannot turn a refused tick green.

   Read the same thing on the host, first stop:

   ```
   journalctl --user -u nhms-node27-timeseries-retention.service -n 30 --no-pager
   ```

   `retention.log` remains the complete transcript and is still the right
   place for anything older than the journal retains, or for the item 5/6/7
   bracket procedures:

   ```
   grep 'RETENTION_' ~/node27-timeseries-retention-logs/retention.log | tail -20
   ```

   Then follow items 1-7 above from whichever wire code that prints.

   **KNOWN LIMITATION — scope.** The `systemd.err` file lane is retired for
   this unit and, under #1765, for `nhms-node27-resource-governance.service`.
   The other seven node-27 units (`autopipe`, `download`, `frontier-alert`,
   `mvt-cache-retention`, `raw-retention`, `timeseries-compression`,
   `timeseries-compression-replay`)
   still write `StandardError=append:…/systemd.err`, and their alerts (where
   they have one) still quote lifecycle lines only. `StandardOutput=append:`
   is unchanged here, but do not read it as the bracket destination: the
   wrapper writes nothing at all to stdout. Its `start` / `done rc=` bracket
   lines are appended straight to `retention.log`
   (`scripts/node27_timeseries_retention_once.sh:143,:158`) and the runner's
   combined output now goes to stderr, so `systemd.log` is a stdout catch-all
   for anything the wrapper or runner might print in future — normally empty.
   Look for the bracket lines in `retention.log`; they are NOT duplicated into
   the journal.

   **Deployment is MANUAL** — node-27's units are user-scope
   (`~/.config/systemd/user/`), so `git pull --ff-only` updates only the
   Python behind `ExecStart`; it installs neither the new template nor the
   `OnFailure=` line into the live unit:

   ```
   install -m 0644 ~/NWM/infra/systemd/nhms-node27-unit-failure-alert@.service \
     ~/.config/systemd/user/
   install -m 0644 ~/NWM/infra/systemd/nhms-node27-timeseries-retention.service \
     ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user show nhms-node27-timeseries-retention.service -p OnFailure
   systemctl --user start nhms-node27-unit-failure-alert@smoke.service   # channel smoke, touches no DB
   ```

   The `show` output must be non-empty and name the instance. Smoke-testing
   the ALERT unit is safe; **never** `systemctl --user start` the retention
   unit to test this wiring — that is a live enforcing tick and irreversibly
   drops production chunks.

   The `install` + `daemon-reload` above is ALSO what the `#1712`
   `StandardError=journal` change needs, and the same two commands with
   `nhms-node27-resource-governance.service` are what the `#1765`
   `OnFailure=` change needs. Until they are run, the deployed units keep
   their old lanes no matter what the repo says.

   **Compression unit (`#3380`).** `nhms-node27-timeseries-compression.service`
   declares the same `OnFailure=`. The alert template is already installed and
   in use by the retention and governance units, so only the unit itself is
   installed, and the smoke start is skipped (the channel is live, and the
   start sends real mail):

   ```
   install -m 0644 ~/NWM/infra/systemd/nhms-node27-timeseries-compression.service \
     ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user show nhms-node27-timeseries-compression.service -p OnFailure
   ```

   Do this away from the 04:25Z tick, and **never** `systemctl --user start`
   the compression unit to test the wiring: that is a live enforcing tick.
   This unit keeps `StandardError=append:` to
   `/home/nwm/node27-timeseries-compression-logs/systemd.err`, so the alert
   mail's journal excerpt holds only systemd's own lines; read the error in
   that file and in the receipt. A tick that ends `deferred` exits 0 and sends
   no mail.
9. **Root-volume discipline for this host (#1765).** A two-day pytest run on
   node-27 filled `/` (98 GB) with 27 GB of `/tmp/pytest-of-nwm`. Two halves,
   both required:

   - **Repo side (already in `pyproject.toml`):**
     `tmp_path_retention_policy = "failed"` — only failing tests keep their
     `tmp_path` directory, so a green session leaves nothing behind. This is
     the growth bound; it is not a volume-size argument.
   - **Host side (nwm login profile on node-27):**

     ```
     mkdir -p /home/nwm/tmp && export TMPDIR=/home/nwm/tmp
     ```

     so pytest's `pytest-of-nwm` root lands on `/home` instead of `/`. The
     `mkdir -p` is not optional: `TMPDIR` **fails open** — Python's
     `tempfile.gettempdir()` silently falls back to `/tmp` when the directory
     is missing, and the run would go back on the root volume without saying
     so. Verify by looking for the directory, not only at `df`:

     ```
     ls -d /home/nwm/tmp/pytest-of-nwm && ls -d /tmp/pytest-of-nwm 2>&1
     df -h / /home
     ```

     Since 2026-11-05 `/home` also holds the current host PGDATA
     (`/home/nwm/nhms-primary/pgdata`), so temporary-test residue and other
     residual filesystem use there compete directly with the DB working set.
     The bound that makes temporary retention safe is the policy above, not
     volume size.

     **Separate `/home` telemetry from PGDATA working-set capacity.**
     In `scripts/node27_resource_governance.py`, `AuditThresholds.home_free_warn_bytes`
     still drives `HOME_FREE_BELOW_WARNING`; this independent warning does not
     become a critical or provide destination headroom. #2273 corrected source
     uses `working_set_free_bytes` and `working_set_filesystem` with resolved
     `path`, `device_identity`, `status` (`ok`, `unavailable`, `ambiguous`) and
     bounded `blockers`. It observes configured PGDATA directly using
     `statvfs.f_bavail`; no path-prefix/label selection or `/home` fallback.
     Same-device aliases are safe; conflicting target/PGDATA-usage identities
     are ambiguous. The existing PGDATA `du` is reused, not scanned twice.

     Since #3379 the capacity critical is an ingest runway, not a projected
     peak: `_recommendations` emits `PGDATA_INGEST_RUNWAY_BELOW_CRITICAL` when
     `working_set_free_bytes - safety_margin_bytes` is less than
     `runway_critical_days * daily_arrival_bytes` (3 days by default); equality
     fits. `daily_arrival_bytes` is read from the catalog: per canonical
     governed hypertable the largest uncompressed chunk per day of its
     interval, summed; `_legacy` chunks count in `uncompressed_bytes` only. The
     comparison does not wait for the watermark, a zero rate reduces it to
     "free below the margin", and a successful catalog read without a usable
     rate is `WORKING_SET_UNAVAILABLE`. `projected_peak_bytes` stays in the
     receipt as evidence and no recommendation reads it;
     `PROJECTED_PEAK_EXCEEDS_WORKING_SET_FREE` is no longer emitted. Operator
     reading and the limits of the rule (growth other than ingest is covered
     only by the margin) are in `production-ops/artifacts-and-storage.md`.
     Missing/unreadable/ambiguous target evidence emits
     `WORKING_SET_FILESYSTEM_UNAVAILABLE` critical even with an empty working
     set. Unavailable existing `du` independently emits `PGDATA_USAGE_UNAVAILABLE`.
     Projection/catalog/watermark status is separate from capacity validity:
     `WATERMARK_UNAVAILABLE` and `WORKING_SET_UNAVAILABLE` remain criticals,
     as do `ROOT_FREE_BELOW_CRITICAL` and `HYPERTABLE_INDEX_RATIO_HIGH`.
     Since #3593 the unit inventory is judged too: a listed unit whose observed
     `LoadState` is not `loaded` is `SYSTEMD_UNIT_NOT_LOADED`, a loaded listed
     timer whose `UnitFileState` is not `enabled` is `SYSTEMD_TIMER_NOT_ENABLED`,
     both critical; a unit whose state could not be queried raises neither.
     Since #3598 the same two rules also judge the system-scope lane units
     (`SYSTEM_SCOPE_SERVICES`: the canonical-retention service and timer),
     read by a second query without `--user` and recorded under the receipt
     key `systemd.system_services`; such a finding's evidence carries
     `scope: "system"`.
     Database-size recommendations remain `info`, not a critical proxy for
     destination capacity. The lag (172800 seconds), the safety margin and the
     other thresholds are unchanged; the peak formula still fills
     `projected_peak_bytes`.

     `build_receipt`, `_critical_codes` and `main` own the audit/exit contract:
     non-completed audit or any critical produces exit 1; rejected config exits
     2. Warnings alone do not trigger it. Critical stderr retains
     `RESOURCE_GOVERNANCE_CRITICAL:<code>`; the capacity criticals add the
     destination path/device and available bytes (the runway critical also
     `ingest_runway_days`, `daily_arrival_bytes`, the safety margin and
     `uncompressed_bytes`; the two filesystem criticals the PGDATA usage
     status), without DSN/password/raw secret-bearing exception text; each
     systemd-unit critical adds `systemd unit: unit=… LoadState=… UnitFileState=…`.
     The existing
     `node27_resource_governance_once.sh` tee/PIPESTATUS route and
     `nhms-node27-resource-governance.service` `OnFailure=` chain into
     `node27_unit_failure_alert_once.sh` preserve the journal evidence.

     The main audit identifier remains `nhms.node27_resource_governance.audit.v1`.
     Cold receipt schema 1.0/history reading still accepts no-working-set
     receipts and the historical closed `home_free_bytes` shape; current
     producers use only the new closed destination shape, never a hybrid or
     writer alias. Historical home evidence cannot certify current capacity.
     This describes corrected source, **not deployment of #2273 or service
     health**: until the authorized window, old pinned runtime is distinct.
     Read the newest receipt and require §4.10's exact-target proof before I8;
     do not release foreign holds/pins or enable cold storage for this repair.

   **Never** put `--basetemp` in shared config (`pyproject.toml`, CI): it
   clears its target on every run and would apply to the Mac and to CI too.

   Two wrapper locks still live on `/`, and that is **accepted, not
   overlooked**: `scripts/node27_raw_retention_once.sh` defaults its primary
   `LOCK_PATH` (`:113`) and `scripts/node27_timeseries_retention_once.sh` its
   bootstrap lock (`:131`, the runner holds a separate DB-scoped one) to
   `/tmp/...`. They are `flock` targets, effectively zero bytes, and moving
   them changes single-instance semantics on a live lane for no capacity gain.
   The resource-governance lock DID move (`$LOG_ROOT`) because that audit's
   whole job is to report `/` filling up.

### 8.7 Salvage-backed windows

`salvage_backed_windows[]` in an `enforced` receipt is **always `[]`**, and
that empty list is a positive statement rather than missing information: it
says *no archive evidence backed this deletion at all*. There is no recovery
lane for anything the tick dropped.

The field predates #1370. It was written when the retention gate could still
consult an archive-completeness receipt and record the db-export windows that
had been vouched for; with the archive lane retired the runner has no such
input and emits the empty array unconditionally. It is kept in the receipt
schema (unchanged since `1.1`) so current ticks, the historical receipts under
`docs/runbooks/receipts/tier-node27-timeseries-storage/timeseries-retention/`,
and the schema itself all keep the same shape.

Do not read `[]` as "everything dropped was archive-covered". In a historical
`enabled`-mode receipt an empty list meant "no db-export subject overlapped
this drop window"; in every current receipt it means nothing was covered.

## 9. Write-path least-privilege roles (`#1774`)

Until this section existed, **every** recurring write unit on node-27 connected
as the PostgreSQL superuser `nhms` (live `pg_roles`, 2026-09-02: only `nhms`
(super) and `nhms_display_ro`). A superuser can `COPY … FROM PROGRAM`, i.e.
execute shell commands as the database OS user, on the host that also serves
`https://test.nwm.ac.cn`. The read side had a role boundary; the write side had
none. The templates already named `nhms_ingest_rw` / `nhms_download_rw` — the
roles had simply never been provisioned, so the deployment fell back to the
superuser.

Executable form: `db/roles/node27_write_roles.sql`, run through
`scripts/node27_provision_write_roles.sh`. OpenSpec change
`node27-write-path-roles`.

### 9.1 The measured ownership finding (the issue's core unknown)

Measured in a disposable `timescale/timescaledb:2.10.2-pg15` container (the
node-27 versions); full transcript in
`openspec/changes/node27-write-path-roles/evidence/local-container-transcript.md`.

- `compress_chunk`, `decompress_chunk`, `drop_chunks`, `chunks_detailed_size`,
  chunk `ANALYZE` and `ALTER … SET TABLESPACE` require the **hypertable owner**.
  A plain non-superuser role is enough — superuser is not.
- `ALTER TABLE <hypertable> OWNER TO <role>` **cascades** to the existing chunks
  and to the compressed hypertable, and chunks created later (including chunks
  created by the role's own INSERT) inherit the owner. There is no per-chunk
  work.
- A **DML-only** grantee can read `timescaledb_information.chunks`, INSERT into
  new and compressed ranges and DELETE in uncompressed chunks, but is refused
  `compress_chunk` (`must be owner of hypertable`), `COPY … FROM PROGRAM`,
  `CREATE ROLE` and `CREATE DATABASE`, and its `ANALYZE` is **skipped with a
  warning** rather than refused.
- That last one is why ownership is not optional. PG 15 has no `MAINTAIN`
  privilege, and the autopipe stats guard grades a skipped ANALYZE as
  `status="warning"` (`scripts/node27_autopipeline.py:1490`) — the tick stays
  green while the leg is dead. Both legs are affected: the #1643 frontier-chunk
  leg (`:1482`) and the #1468 authority-table repair leg
  (`_STATS_GUARD_AUTHORITY_CANDIDATES_SQL`, `:1419-1435`, run every tick at
  `:1663`).
- `ALTER DEFAULT PRIVILEGES FOR ROLE nhms IN SCHEMA …` does cover tables a later
  migration creates as `nhms`, so the drift window between a migration and the
  next provision run is writable — only ANALYZE degrades.

Consequence, and the accepted residual: `nhms_ingest_rw` owns every relation in
`core`, `hydro`, `met`, `ops`, `map`, `flood`, so its blast radius is "drop or
truncate any application relation". That is smaller than superuser — no *direct*
program execution, no role/database creation, no direct catalog escape — and it
is what keeps both stats-guard legs and all tiering functions alive.

Ownership also carries `CREATE RULE` / `CREATE TRIGGER`, and a rule action or a
trigger body executes as the role that **writes** the relation, not as the role
that created it. Migrations, seeds and the replay supervisor still write as the
superuser `nhms` (§9.2), so an owner-planted object is an indirect path to
`pg_read_file`, `lo_export` into PGDATA and `COPY … TO PROGRAM`. Two mitigations
ship with the provision SQL and neither replaces the other:

- **prevention** — a superuser-owned `ddl_command_start` event trigger
  (`nhms_guard_no_write_role_rules_triggers`, installed in the additive phase so
  it exists before the transfer grants the ability) refuses `CREATE/ALTER/DROP
  RULE` and `CREATE/ALTER/DROP TRIGGER` whenever `session_user` is either write
  role. The write roles hold no membership, so `SET ROLE` cannot dodge it, and a
  non-superuser can neither drop nor disable an event trigger. **Measured gap:**
  TimescaleDB's process-utility hook takes `CREATE TRIGGER` on a *hypertable*
  down its own path and never fires `ddl_command_start`, so the guard refuses
  the write roles on ordinary tables and on chunks but **not** on a hypertable
  (including the internal `_compressed_hypertable_N` the transfer hands them).
  That gap is detection-only, below;
- **prevention, second lever (full mode only)** — `REVOKE TEMPORARY ON DATABASE
  <db> FROM PUBLIC`, re-granted to `nhms_display_ro`. `pg_temp` is the **only**
  schema in which a write role can create a FUNCTION (they hold USAGE, never
  CREATE, on the six schemas and on `nhms_guard`), so this removes the
  body-authoring surface itself rather than detecting its use. TEMP arrives
  through PUBLIC (`datacl` `=Tc/nhms`), so a per-role `REVOKE` is a no-op —
  measured. It is the one statement in the change that **takes** a privilege
  away, so it runs in the post-merge full mode and never in `--roles-only`;
- **detection** — the audit enumerates `pg_rewrite` (minus view `_RETURN` rules)
  and `pg_trigger` (minus internal triggers and TimescaleDB's blocker, excluded
  by **function identity**, `tgfoid = _timescaledb_internal.insert_blocker()`,
  never by name) in the six schemas **plus every `_timescaledb_internal`
  relation owned by a write role** (owner-scoped, so TimescaleDB's own catalog
  tables are never scanned) against the explicit allow-list of the four `met`
  triggers from `db/migrations/000043_canonical_grid_snapshot.sql`, and asserts
  the event trigger is present, enabled and superuser-owned. Strict audit →
  error, exit 3; `--roles-only` → `WARNING`.

  Why identity and not the name: on a hypertable — the one relation class where
  the event trigger does not fire — the write role can
  `CREATE OR REPLACE TRIGGER ts_insert_blocker … EXECUTE FUNCTION <anything>`
  and inherit a name-keyed exclusion (measured, transcript §16).

  **TimescaleDB coupling, stated so it is not discovered during an upgrade:**
  the identity key is the literal
  `to_regprocedure('_timescaledb_internal.insert_blocker()')`, correct as of
  TSDB 2.10.x (node-27's version). If an extension upgrade renames or relocates
  that function, `to_regprocedure` returns NULL rather than raising, the
  exclusion matches nothing, and **every genuine blocker on a write-role-owned
  hypertable or chunk becomes an inventory hit** — so every strict audit,
  including the mandatory §9.6 one before each superuser write, exits 3 until
  the key is re-checked against the new extension. The failure is loud and
  fail-closed, not silent; re-point the literal in
  `db/roles/node27_write_roles.sql` as part of any TimescaleDB upgrade.

`ALTER TABLE` cannot go into the event trigger's tag list — the cold-residency
lane needs `ALTER TABLE … SET TABLESPACE` — so the two `ALTER TABLE` forms of
the same gadget are covered by detection only, in the same audit:

- **function-provenance sweep** — every column `DEFAULT` (including `STORED`
  generated columns), `CHECK` constraint, rule action and trigger function in
  the six schemas and in the write-role-owned `_timescaledb_internal` relations
  is resolved to the functions it calls, and each of those is judged by
  **provenance**, because the expression is evaluated with the authority of
  whoever writes the row. A function is untrusted when **any** of these holds:
  it lives in a temp schema (`pg_temp_%` / `pg_toast_temp_%`); its owner is not
  a superuser; `nhms_ingest_rw` cannot itself `EXECUTE` it (that is how
  `DEFAULT length(pg_read_file('/etc/hostname'))` is caught); or it is **not on
  the migration allow-list**. Each finding names the leg that fired.
  **Executability alone was the round-3 hole**: a function the write role
  authored in `pg_temp` passes it (the role owns it), and so does
  `set_config('session_replication_role','replica',false)`.
  **Why the last leg is an allow-list and not a deny-list — round 4.** It began
  as a deny-list of `pg_catalog` functions with a superuser-only effect, and
  `pg_catalog.query_to_xml` walked through it: PUBLIC-executable,
  superuser-owned, and its effect is *"evaluate this SQL string as the caller"*,
  so one column `DEFAULT` restored both round-3 gadgets with the strict audit at
  exit 0 (measured; thirteen more `*_to_xml*` siblings share the shape).
  Enumerating effects cannot close a function whose effect is "run this string",
  so the list was inverted. Trusted was eleven names in **two provenance
  classes** until `000064` (#2048); it is now the ten derived names and the
  ledger-backed class is empty:
  - **derived from `db/migrations/**`** (ten): the four `met` trigger functions
    from `000043`, and `pg_catalog.{now, nextval, gen_random_uuid, btrim,
    float8, int8}`. The last two are catalog references nobody writes as a
    call — `float8` is the cast function `::double precision` resolves to
    inside `000048`'s `STORED` generated column, and `int8` is the **implicit**
    `int4`→`int8` coercion the parser wraps around an integer-literal `DEFAULT`
    on a `BIGINT` column (`000035`'s two `run_display_coverage` counters:
    `pg_get_expr` prints just `0`, while the stored tree holds
    `int8(<int4 const>)`). A unit test re-derives this set from the tree and
    asserts **equality**, so a derivation that stops deriving is red;
  - **ledger-backed, not derivable here** (none since `000064`; one before):
    `pg_catalog.jsonb_typeof` WAS on the list, reached by
    `flood.run_product_quality`'s `residual_blockers` / `unavailable_products`
    `CHECK`s. Their migrations
    (`000034_return_period_run_quality_materialization.sql`,
    `000036_run_product_quality_explicit_source.sql`) are recorded as applied by
    the migration superuser in node-27's `public.schema_migrations`, but neither
    file is under `db/migrations` any more (the listing jumps
    `000033 → 000035 → 000037`). It was pinned in the test's
    `_LEDGER_ALLOW_LIST` with that reason, asserted disjoint from the derived
    set. #2048 then repaired that repo/production drift forward: `000064`
    drops the retired `flood` schema, the `CHECK`s go with it, and the entry
    was removed from the SQL array and from `_LEDGER_ALLOW_LIST` (now empty;
    a test refuses any reason sourced from a retired `flood` migration).
    Sequencing consequence: while `flood` still exists the current SQL's strict
    audit is red (`jsonb_typeof` untrusted), so every pre-write audit-only pass
    until `000064` has run reads the **pinned** source, wherever the checkout is:
    write `git -C /home/nwm/NWM show e340dbc10:db/roles/node27_write_roles.sql`
    to a file, check it is non-empty, then feed it with `<` to the audit-only
    command below (a plain pipe would hand psql empty input, rc 0, if `git show` failed)
    (#2048 design D3; the window procedure is in that change's `tasks.md` §5).

  Everything else, in any schema, is reported. Both entries T7 added were
  `IMMUTABLE`, `STRICT` and pure (measured): a width widening and a jsonb type
  tag — no filesystem, no string evaluation, no session state.
  **T7 first contact, and how it was resolved.** The first `--roles-only` run
  against the production catalog measured **2 untrusted** out of 19 distinct
  functions over 138 scanned expressions/triggers — `pg_catalog.int8` and
  `pg_catalog.jsonb_typeof`, both **migration-authored**, neither an
  escalation. They were resolved by **extending the list, not by absorbing
  them**: the derivation gained an implicit-coercion branch that reproduces
  `int8` from `000035` (measured mapping, transcript §20.1), and `jsonb_typeof`
  got a ledger-only provenance record naming the two retired `flood`
  migrations (removed again with the `flood` `CHECK`s by `000064`, #2048). Widening a predicate — "trust `pg_catalog` casts", "trust
  `IMMUTABLE` functions" — would have re-opened exactly the round-4 hole, since
  `query_to_xml` is `pg_catalog`-resident and `PUBLIC`-executable too.
  **One structural carve-out:** a `pg_catalog` function reached *only* as an
  operator implementation (`:opfuncid` — `>=`, `<>`, `~`, `->>`, and the ten
  chunk-range `CHECK`s TimescaleDB writes per hypertable) is trusted **provided
  it is not `VOLATILE`**. On PG 15.2 all 799 `pg_catalog` operator-backing
  functions are non-volatile and none of the `*_to_xml*` / `pg_read_file` /
  `set_config` family backs an operator (measured), so the volatility condition
  costs nothing today and keeps the carve-out structural rather than empirical.
  The carve-out is `pg_catalog`-only, so a PostGIS operator (schema `public`)
  would still be reported.
  **Operational cost, stated plainly:** the criterion is the LIST, not a
  judgement about the effect, so a harmless-but-unlisted function is reported
  too (`DEFAULT upper('x')` → exit 3, measured). A migration that starts
  referencing a new function therefore has to extend the allow-list in
  `db/roles/node27_write_roles.sql`; a unit test derives the expected set from
  `db/migrations/**` (at any depth) and runs in the PR's full pytest suite, so the failure
  lands on the migration's own PR and not on the live audit.
  Implementation note for whoever edits it: `pg_depend` records **nothing** for
  pinned catalog functions, so the sweep reads the stored parse trees (`adbin` /
  `conbin` / `ev_action`) directly;
- **presence, shape and `tgenabled` check** — `ALTER TABLE … DISABLE TRIGGER`
  carries no rule/trigger DDL tag, so the event trigger never sees it and the
  inventory still lists the trigger; a *dropped* trigger leaves no row for an
  inventory to look at at all; and `CREATE OR REPLACE TRIGGER` **reshapes one in
  place** — `… WHEN (false) EXECUTE FUNCTION <the same function>` keeps the
  `(schema, table, name)` triple, keeps `tgenabled = 'O'` and keeps an
  allow-listed `tgfoid` while the guard is functionally off (measured, transcript
  §19). So all four allow-listed triggers must be present (`count(*) = 4`),
  `tgenabled = 'O'`, **and** carry the shape migration `000043` gives them:
  `tgfoid` (by `to_regprocedure` identity), `tgtype` (23 / 19 / 19 / 11 for
  `BEFORE INSERT OR UPDATE` / `BEFORE UPDATE` ×2 / `BEFORE DELETE`, all
  `FOR EACH ROW`), `tgqual IS NULL` (no `WHEN` clause) and `tgnargs = 0`. A
  finding names the part that drifted
  (`met.canonical_grid_cell.canonical_grid_cell_immutable_trg: tgqual`). This is
  a superuser-lane detection: the write roles are refused `CREATE TRIGGER` on
  these ordinary `met` tables by the event trigger;
- **authoring-surface check** — the write roles must be able to create an object
  **nowhere**, because three of this change's residual arguments (the
  `:opfuncid` carve-out, `RowCompareExpr`, `CoerceViaIO`/`CoerceToDomain`) rest
  on "the write role can author no function, operator or type". Both halves are
  now asserted: `has_database_privilege(<write role>, current_database(),
  'TEMP')` must be false, and `has_schema_privilege(<write role>, n.oid,
  'CREATE')` must be false for **every** `pg_namespace` row. The state is printed
  in every mode (expected `(none)` for both roles after the full-mode
  tightening); the verdicts are strict-only, for the reason in §9.6. A
  **schema `CREATE` re-grant** is a security regression rather than a
  convenience: with one `GRANT CREATE ON SCHEMA met TO nhms_ingest_rw` the role
  can wrap a non-volatile `pg_catalog` function in an operator of its own and
  reach the sweep as `via_op_only` + non-volatile, i.e. trusted — measured end to
  end in transcript §19, where a superuser `INSERT` evaluated the resulting
  column `DEFAULT` and handed the write role `data_directory`, a GUC it is
  refused directly.

All legs: strict audit → error, exit 3; `--roles-only` → `WARNING` (the two
authoring-surface verdicts are strict-only). Still open, recorded not fixed:
removing the superuser-write half itself (migrations and replay off `nhms`),
which is out of this change's scope.

### 9.2 Measured privilege inventory per component

Derived by static scan from each unit's entrypoint (DML, `ANALYZE`,
`CREATE/ALTER/DROP`, `SET TABLESPACE`, `psql --file`, `pg_dump`, `pg_restore`)
plus the container probes above. `tests/test_node27_write_roles.py` re-runs the
scan and fails if a lane grows a requirement this table does not cover.

| Unit (systemd) | Entrypoint | Measured DB requirement | Role |
|---|---|---|---|
| `nhms-node27-autopipe.service` | `scripts/node27_autopipeline.py` | DML across `core`/`met`/`hydro`/`ops`/`map`; **`ANALYZE` on frontier chunks and on authority tables** → ownership. No `compress_chunk`/`drop_chunks`/policy calls, no runtime `CREATE TABLE`/`CREATE INDEX`/`TRUNCATE`/`REFRESH MATERIALIZED VIEW` | `nhms_ingest_rw` |
| `nhms-node27-download@<SOURCE>.service` | `scripts/node27_download_once.sh` → `node27_download_cycles.py` → `nhms-gfs`/`nhms-ifs download` | DML on `met.data_source` and `met.forecast_cycle` only: the wrapper requires `DATABASE_URL` when it sources its env file (`scripts/node27_download_once.sh`, blocked reason `DATABASE_URL_MISSING`), and the adapters write through `PsycopgMetStore` (`workers/data_adapters/gfs_adapter.py::GFSAdapter.from_env`, `ifs_adapter.py::IFSAdapter.from_env` → `packages/common/met_store.py::PsycopgMetStore.ensure_data_source` / `::upsert_forecast_cycle` / `::update_forecast_cycle`). There is no SQL text under `workers/data_adapters/` itself; the `met.*` forcing DML is applied from the ingest lane | `nhms_download_rw` (DML on `met` only) |
| `nhms-node27-timeseries-compression.service` (compression leg) | `scripts/node27_timeseries_compression.py::_default_compress_chunk` | `compress_chunk(regclass)` → ownership; read-only watermark query | `nhms_ingest_rw` |
| Withdrawn cold-residency leg (source retirement complete; R3 removed cold grant/positive audit from repository source; not a deployment instruction) | `scripts/node27_cold_residency.py` → `packages/common/compressed_chunk_cold_residency.py` | Historical `ALTER TABLE/INDEX … SET TABLESPACE nhms_cold` and tablespace `CREATE`; source retirement does not authorize live `REVOKE`/`DROP` | historical `nhms_ingest_rw` requirement only |
| `nhms-node27-timeseries-retention.service` | `scripts/node27_timeseries_retention.py::_default_drop_chunk` | `drop_chunks(...)` → ownership | `nhms_ingest_rw` |
| `nhms-node27-timeseries-compression-replay.service` (`Type=oneshot`, no timer — operator-triggered, not a recurring lane) | `scripts/node27_timeseries_compression_supervisor.py:101-128,143,331-380` | `pg_dump`, two `migration_apply` steps (`psql --file <migration>`), `docker exec nhms-db pg_restore` — **migration-class DDL** — plus a `decompress` leg (`scripts/node27_timeseries_decompression_replay.py:194`, `decompress_chunk` → hypertable ownership) and, in the same `EXPECTED_COMMAND_SEQUENCE` (`:117-128`), `compression_dry_run` and `compression_enforce`. The exception is scoped by **"one-shot migration-class unit"**, not by which calls it makes: the compression legs are the same ones the recurring lane runs as `nhms_ingest_rw`; the `migration_apply` steps are what that role structurally cannot carry | **`nhms` (documented exception)** |
| archive-rebuild drill (retired lane, #1370; no unit, no template in `infra/env/`) | — | `POSTGRES_ADMIN_URL` against the `postgres` database, `CREATEDB` for `nhms_archive_drill` | **`nhms` (documented exception)** |

Not required by any recurring lane, therefore not granted: schema `CREATE`,
`TRUNCATE`, TimescaleDB policy management (`add_compression_policy` /
`add_retention_policy` — compression and retention are explicit script calls,
not background policies), `pg_execute_server_program`, `CREATEDB`, `CREATEROLE`,
`REPLICATION`, `BYPASSRLS`.

**Superuser-gated *reads* (audited separately — they fail SILENTLY).** A write a
non-owner is not entitled to raises an error; a read does not. `pg_locks` is
**not** row-filtered — every role sees every lock row. What degrades is
`pg_stat_activity`: it keeps one row per backend for every role, but **masks the
`query` / `state` / `wait_event*` columns of other users' sessions** unless the
role holds `pg_read_all_stats`. A "no concurrent writer" or "no in-flight
`compress_chunk`" guard running as `nhms_ingest_rw` therefore reads `NULL` where
it expected the other lane's statement text and goes permanently green instead of
failing. `pg_locks` stays inside the guard's scan pattern because it is only ever
useful joined back to that masked view (pid → who/what). Schema `pg_toast`
likewise has no `USAGE` granted to `PUBLIC`.

Scanned the converted lanes for `pg_stat_activity`, `pg_locks`, `pg_toast.`,
`pg_stat_file`, `pg_ls_dir`, `pg_read_file`, `pg_read_binary_file`,
`pg_terminate_backend`, `pg_cancel_backend`, `pg_reload_conf`: **no executed
hit** — every match is a `#` comment (the #1714 `fallback_application_name`
attribution notes). The live callers all sit outside the conversion: the replay
lane's quiescence checks
(`node27_timeseries_compression_supervisor.py:1281,1311`,
`node27_timeseries_compression_capture.py:338-340`) keep the superuser;
`node27_resource_governance_collection.collect_postgres`, `node27_external_contract_snapshot.py:115`
and `node27_river_identity_backfill.py:289` (deleted in bd06c6ddc, #2500) belong to lanes with no converted
template. On `pg_toast` specifically, `compressed_chunk_cold_residency.py` (retired in 92b1cfbb8, #1895) models
TOAST members for classification but never names them in SQL — `_lock_sql` is fed
by `lockable_heaps()` (`relkind == "r"`, TOAST heaps are `'t'`) and `_move_sql` by
`origin_shell_members()`; the TOAST relocation rides the
`decompress_chunk`/`compress_chunk` rewrite. The one direct
`ALTER TABLE pg_toast.… SET TABLESPACE`
(`compressed_chunk_cold_probe/scenarios.py:80-83`, retired in 92b1cfbb8, #1895) ran against the probe's own
disposable cluster as that cluster's superuser. Therefore **no
`GRANT USAGE ON SCHEMA pg_toast` and no `GRANT pg_read_all_stats` is granted.**
`test_converted_lanes_do_not_read_superuser_gated_catalogs` fails the suite if a
converted lane later grows one of these reads.

The one-time `CREATE TABLESPACE nhms_cold` (#1894) stays superuser by nature and
lived in the install/probe paths (`node27_cold_tablespace_engine.py:201`,
`compressed_chunk_cold_probe/shell.py:319`; both retired in 92b1cfbb8, #1895), not in the recurring unit.

### 9.3 Provision (staged: additive first, ownership second)

Both phases run from the deployed checkout on node-27,
`docker exec -i nhms-db psql -U nhms -d nhms` under the hood. The script is
**idempotent** and must be re-run after every migration (§9.6).

```bash
# Phase 1 — ADDITIVE. Safe on the live primary with every unit still running as
# `nhms`: creates the roles, DML grants, sequence USAGE, default privileges and
# the conditional cold-tablespace grant, then runs the negative
# COPY ... FROM PROGRAM probes and a NON-strict audit. Executes no
# `ALTER ... OWNER TO`, takes no relation lock.
# Read them, never type them into the command line: an `export VAR='…'` lands
# verbatim in ~/.bash_history (and in the scrollback of a shared ssh session).
# `read -rs` echoes nothing and stores nothing. Unset = leave an EXISTING role's
# password unchanged; a role this run CREATES then has no password and cannot log
# in over TCP until a later run sets one.
read -rs NODE27_INGEST_RW_PASSWORD   && export NODE27_INGEST_RW_PASSWORD
read -rs NODE27_DOWNLOAD_RW_PASSWORD && export NODE27_DOWNLOAD_RW_PASSWORD
bash scripts/node27_provision_write_roles.sh --roles-only
unset NODE27_INGEST_RW_PASSWORD NODE27_DOWNLOAD_RW_PASSWORD
```

Expected: `NOTICE: copy-from-program refused for …` twice, all five privilege
flags `f` for both roles, the rule/trigger inventory showing exactly the four
allow-listed `met` triggers, and an owner-drift list that still shows `nhms`
everywhere — that list is *expected* in this phase, and the run exits 0. This
phase also installs the `nhms_guard_no_write_role_rules_triggers` event trigger,
which is why it is run **before** the merge and before any ownership transfer.

Password handling: the two values live only in the operator's shell environment
and are forwarded to `psql` **by name** (`docker exec -e VAR`), so they never
appear in the repo, in an argv, in `docker inspect`, or in the runner's
`bash -x` execution trace (the presence check uses `${!var:+x}`, which traces as
`[[ -n x ]]`). What `-e VAR` does **not** hide: the value is in the environment
of the operator's shell, of the `docker` client process and of `psql` inside the
container, all readable by any process running as the same uid (`/proc/<pid>/environ`,
`docker inspect` on the exec, `ps eww` on some systems) — it is kept out of
argv, the repo and the server log, not out of the machine. `ALTER ROLE … PASSWORD`
is logged verbatim by the server whenever `log_statement` is `ddl`/`mod`/`all`,
so the SQL wraps both ALTERs in `SET log_statement = 'none'` /
`SET log_min_duration_statement = -1` and restores them immediately after
(proved against a container started with `-c log_statement=ddl`; see the
transcript appendix). Residual: if the `ALTER ROLE` itself **fails**,
`log_min_error_statement` still writes the statement to the log — treat a failed
password set as a credential to rotate.

```bash
# Phase 2 — OWNERSHIP TRANSFER. Timer-stopped window (§9.4).
bash scripts/node27_provision_write_roles.sh
```

Phase 2 additionally captures `relacl` and `nhms_display_ro`'s effective
`SELECT` set before and after, runs the transfer, diffs both, applies the **TEMP
tightening**, and ends with the **strict** audit.

The tightening is `REVOKE TEMPORARY ON DATABASE nhms FROM PUBLIC` followed by
`GRANT TEMPORARY ON DATABASE nhms TO nhms_display_ro`. It is the only statement
in this change that takes a privilege away, which is exactly why it is here and
not in phase 1: phase 1 must stay additive and reversible on a live primary
before the merge. What it buys is prevention rather than detection — `pg_temp`
is the only schema in which a write role can create a function, and a function
it authors is a body a superuser writer would evaluate (§9.1). Measured on the
container (transcript §16): after it, `CREATE TEMP TABLE` and
`CREATE FUNCTION pg_temp.x()` are refused for both write roles and still work
for `nhms` and `nhms_display_ro`; INSERT into a new chunk, `compress_chunk`,
`decompress_chunk`, `drop_chunks`, `ANALYZE` and `SET TABLESPACE` under
`nhms_ingest_rw` are unaffected; `--roles-only` on a fresh database leaves
`datacl` untouched. If some other role on node-27 turns out to need TEMP, grant
it explicitly next to the display grant — do not put it back for `PUBLIC`.

How the transfer treats the display API — it is public, cannot be stopped, and
holds `AccessShareLock` on served relations while `ALTER … OWNER TO` wants
`AccessExclusiveLock` down the chunk tree:

- one autocommitted `ALTER … OWNER TO` statement **per relation** (psql
  `\gexec`), never one `DO` block and never one transaction. The
  `AccessExclusiveLock` is held for **one statement** — for a hypertable, the
  whole chunk tree within that one statement — bounded by that `ALTER`'s own
  `lock_timeout`, and released at its end rather than at the end of the loop. A
  display query arriving mid-`ALTER` waits for **that statement**, not for the
  rest of the pass;
- `SET lock_timeout = '5s'`, and a relation that times out is skipped, not
  waited on;
- up to 5 passes, each re-selecting only what is still owned by somebody else.
  **The effective retry window is
  `max-passes × lock_timeout + (max-passes − 1) × pass-interval`** — by default
  5 × 5 s + 0 = 25 s of wall clock, because the passes run back-to-back; with
  `--pass-interval 30` the same 5 passes span 25 s + 4 × 30 s = 145 s, since
  the interval is slept *between* passes and never after the last one. Against a
  holder that never releases inside that window the run ends as a partial
  transfer (exit 3), not as an unbounded wait. Widen it with `--max-passes` /
  `NODE27_WRITE_ROLES_MAX_PASSES` (at most 100), or space the passes with
  `--pass-interval <seconds>` / `NODE27_WRITE_ROLES_PASS_INTERVAL` (default `0`,
  at most 3600; the interval is only slept when another pass will actually run)
  when the holder is a long display scan rather than a transient one. Both upper
  bounds are typo guards and refuse with exit 2 — the cutover runs in a
  timer-stopped window;
- tables/partitioned tables before sequences (an `OWNED BY` sequence follows its
  table; a standalone `ALTER SEQUENCE … OWNER TO` on one is refused), then views
  and materialized views;
- an absent schema (`flood`, provisioned outside `db/` when this was written, is a
  retired schema dropped by `000064`, #2048) and an absent
  `nhms_cold` tablespace are tolerated, not fatal.

**Exhaustion is a partial, audit-visible transfer, never a rollback.** The audit
lists the relations still owned by `nhms`, the runner exits 3, and the env
cutover does not proceed. That state is safe: every unit still connects as the
superuser `nhms`, for which the owner check short-circuits, so tiering and
ANALYZE keep working on relations `nhms` no longer owns. Re-run the script.

Exit codes: `0` clean · `2` usage/environment · `3` refused or incomplete
transfer · `4` `nhms_display_ro`'s SELECT **privilege set** changed. Anything
non-zero means **do not cut the env files over**.

Every `docker exec … psql` invocation in **both** modes has its status
mapped to `3` — the phased runs through `run_or_fail`, the trailing strict audit
through its own captured status (a display-SELECT-set regression, exit 4,
preempts it) — so the underlying status (psql's 1 fatal / 2 connection / 3
script error under `ON_ERROR_STOP`, or docker's own: `1` for a missing
container, `125` for a docker-level failure, `126` for a non-executable command
and `127` for a missing one) never leaks as a runner code — `2` would otherwise read as
this script's "usage / environment error" and `1` is not a documented code at
all. The refusal line names the failing step, e.g.
`FAILED -- remaining-relation count after pass 1 (docker exec/psql exit 2)`.

What exit 4 measures, and only this: `has_table_privilege(nhms_display_ro, rel,
'SELECT')` per relation in the six schemas, identical before and after.
**Limit:** a view or matview *executes* as its **owner** (PG 15 defaults to
`security_invoker = false`), so transferring a view whose body reads a relation
**outside** the six application schemas can make it unreadable for display while
that privilege set stays byte-identical — the gate cannot see it. T7 therefore
enumerates relkind `v`/`m` in the six schemas together with their `pg_depend`
targets outside them **before** the transfer (expected empty on node-27); if the
enumeration is non-empty, add a `SET ROLE nhms_display_ro; EXPLAIN SELECT`
execution probe before proceeding.

**The audit refuses on ANY role membership, in BOTH directions, in every mode.**
Both phases read `pg_auth_members` for `nhms_ingest_rw` and `nhms_download_rw`
and raise (psql exit 3, runner exit 3) on either shape: a membership the write
role *holds* (`SECURITY REGRESSION: role X is a member of Y`) and a grant of the
write role *to somebody else* (`SECURITY REGRESSION: role X has been granted to
Y`). The second one matters as much as the first: `GRANT nhms_ingest_rw TO
nhms_display_ro` leaves every flag false and the writer holding no membership at
all, while letting the read-only display credential `SET ROLE nhms_ingest_rw`
into the whole write and ownership set (measured in the container transcript). The five `pg_roles` flag columns
cannot see one: a single `GRANT pg_write_server_files TO nhms_ingest_rw` leaves
all five `f` while restoring server-side file access through `COPY`, and a
membership in the migration role restores everything it can do. The two write
roles need no membership — their whole privilege set is relation ownership plus
the explicit grants above — so any row is a regression, not a policy judgement.
Revoke it before re-running; do not widen the predicate.

The audit likewise checks the cold-tablespace grant: when `nhms_cold` exists,
`has_tablespace_privilege('nhms_ingest_rw','nhms_cold','CREATE')` must be true
(hard failure under the strict audit, `WARNING` under `--roles-only`); when it is
absent the run says so loudly instead of skipping in silence — the `GRANT` is a
`\gexec` over `pg_tablespace` and emits nothing when the tablespace is missing.

**A revoked `nhms_cold` CREATE grant does not redden `--roles-only` or full
mode**, because both run `do_roles=on` and re-issue the `GRANT` before the audit
looks; it reddens only the audit-only invocation
(`-v do_roles=off -v do_ownership=off -v do_audit=on -v strict_audit=on`, exit
3 — non-strict warns). The same holds for the rule/trigger event trigger, which
the additive phase re-creates. A planted expression or a disabled trigger, by
contrast, is state the provision phases never touch, so it reddens every strict
invocation. That is the point of running the audit-only
invocation as its own check (§9.6), not only as the tail of a provision run.

**Rules and triggers.** Every mode prints the inventory of rules and
non-internal triggers in the six schemas **and in the `_timescaledb_internal`
relations the write roles own** (chunks and `_compressed_hypertable_N` follow
their parent hypertable through the transfer; TimescaleDB's own catalog tables
stay superuser-owned and out of scope); the strict audit refuses anything
outside the four allow-listed `met` triggers from migration 000043, and refuses
a missing, disabled or non-superuser-owned
`nhms_guard_no_write_role_rules_triggers`. When a later migration adds a trigger
in one of those schemas, add it to the allow-list in
`db/roles/node27_write_roles.sql` **and** to `_ALLOWLISTED_TRIGGERS` in
`tests/test_node27_write_roles.py` in the same PR — the guard test derives the
expected set from `db/**` and fails otherwise. All four must also be **present**
(`count(*) = 4` — a dropped guard leaves nothing for an inventory to list) and
still **enabled** (`tgenabled = 'O'` — `ALTER TABLE … DISABLE TRIGGER` leaves the
trigger in the inventory but switches its guard off). TimescaleDB's
`ts_insert_blocker` is excluded from the inventory by **function identity**, not
by name: a `ts_insert_blocker` whose `tgfoid` is not
`_timescaledb_internal.insert_blocker()` is a planted trigger and is reported.

**Stored expressions.** Every mode also prints the function-provenance sweep — a
one-line summary (`N expression(s)/trigger(s) scanned, M distinct function(s)
referenced, K untrusted for a superuser writer`) plus one line per finding, each
naming the leg that fired (`-- temp-schema function`,
`-- owner <role> is not a superuser`, `-- NOT executable by nhms_ingest_rw`,
`-- not on the migration allow-list`) — and the strict audit refuses any column `DEFAULT`, `CHECK`,
rule action or trigger function that reaches an untrusted function (§9.1). A
finding here is not a style problem: the expression runs as whoever writes the
row, which during a migration or a replay is the superuser. Same re-run rule as
above — the sweep reddens the audit-only invocation, and both the additive and
full runs re-check it as their tail.

**T7 expectation on node-27, stated as a number.** The first `--roles-only`
sweep of the production catalog read `138 expression(s)/trigger(s) scanned, 19
distinct function(s) referenced, 2 untrusted for a superuser writer` — the two
being `pg_catalog.int8` (`000035`'s `BIGINT DEFAULT 0` counters and the `flood`
counters) and `pg_catalog.jsonb_typeof` (the `flood.run_product_quality`
`CHECK`s). Both went on the allow-list with their provenance recorded (§9.1);
since `000064` (#2048) dropped `flood`, `jsonb_typeof` is off the list again
because nothing references it. Either way the T7 re-run must read
**`0 untrusted`**; the scanned and distinct
counts are catalog-shaped and will move with the catalog. A **non-zero** count
on the re-run is a new finding and is read the same way the first two were:
identify the authoring migration before touching the list, and extend the list
rather than the predicate.

**TEMP and schema `CREATE`.** Every mode prints both authoring-surface states:
`has_database_privilege(…, 'TEMP')` for `nhms`, `nhms_display_ro` and the two
write roles, and `create_on_schemas` — the schemas each write role holds
`CREATE` on across **every** `pg_namespace` row, expected `(none)` after the
tightening. Both **verdicts** are strict-only: a write role holding TEMP, or
`CREATE` on any schema, is an error in the strict audit and is not even
mentioned in `--roles-only`, because that phase deliberately has not applied the
tightening yet (and is the invocation that runs with `strict_audit` off) — while
it still holds TEMP through PUBLIC it also holds `CREATE` on the auditing
session's own `pg_temp_N`, which is a true statement about a tightening that has
not run. The mandatory audit-only invocation of §9.6 runs strict, so either
privilege re-granted after the cutover is caught there.

Never used, and asserted absent by the guard test: `REASSIGN OWNED BY nhms`
(moves the database, the schemas and extension-adjacent objects) and
`GRANT nhms TO <writer>` (hands the superuser straight back through membership).

### 9.4 Cutover (post-merge, one session)

1. Stop `nhms-node27-timeseries-compression.timer`,
   `nhms-node27-timeseries-retention.timer` and the autopipe timer; confirm no
   in-flight tick, `compress_chunk` or `drop_chunks` in `pg_stat_activity`
   (`drop_chunks` takes `AccessExclusiveLock` on the same chunk tree the transfer
   wants). Run that check **as the superuser `nhms`** — see §9.2: the
   `query`/`state` columns of other users' sessions are masked for a
   non-`pg_read_all_stats` role, so the same query as `nhms_ingest_rw` would look
   quiescent no matter what is running. The display API keeps running.
2. Run phase 2 above. Check: owner-drift list empty, display SELECT-set diff
   empty, rule/trigger inventory limited to the four allow-listed `met`
   triggers (no `_timescaledb_internal` row: chunks and
   `_compressed_hypertable_N` are in scope and must be clean), function-provenance
   sweep summary ending `0 untrusted for a superuser writer`,
   `create_on_schemas` = `(none)` for both write roles and `has_temp` = `f` for
   both (the two authoring-surface states, §9.3),
   `## audit: OK -- no owner drift`.
3. Escalation-surface sweep on the live catalog (once, in this session):
   `SELECT nspacl FROM pg_namespace WHERE nspname='public'` (no legacy `CREATE`
   to `PUBLIC`), `SECURITY DEFINER` functions executable by either write role
   (expect none), and `pg_event_trigger` showing
   `nhms_guard_no_write_role_rules_triggers` enabled and owned by `nhms`.
   Do not read that event trigger as covering hypertables: TimescaleDB handles
   `CREATE TRIGGER` on a hypertable without firing it (measured, transcript
   §15), which is why the inventory follows ownership into
   `_timescaledb_internal`. The
   disposable container has no PostGIS and cannot stand in for this — in
   particular, the function-provenance sweep meets PostGIS functions for the
   first time here, and since round 4 the last leg is an **allow-list**: a
   PostGIS function appearing in a stored expression would be reported as
   `-- not on the migration allow-list`, and the `:opfuncid` carve-out does not
   readmit it because that carve-out is `pg_catalog`-only. Expected on node-27:
   **0** — `db/migrations/**` reference none in a swept clause (`geometry(...)`
   in the table definitions is typmod syntax, and `000037`'s `ST_Multi` sits in
   a one-time `ALTER COLUMN … USING`, neither of which is stored). Any hit is
   investigated before the transfer, not waved through. Two entries that WILL
   appear and are carve-out-covered, so they are not findings:
   `pg_catalog.jsonb_object_field_text` and `pg_catalog.textregexeq`, the `->>`
   and `~` operators inside `000048`'s `STORED` generated column. Print the full
   distinct-function inventory into the receipt (transcript §18.1 shows the
   shape) so the allow-list can be read against what the live catalog actually
   references.
4. Restart the timers.
5. Per-component run under the new roles from a detached worktree with scratch
   env files, **before** touching the live env files: autopipe dry tick (both
   stats-guard legs must report `ok`, not `warning`), compression `--enforce` on
   one eligible chunk (or dry-run if none is eligible), retention dry-run,
   cold-residency dry-run, download dry-run as the no-DB control.
6. Cut the env files over in this order, backing each up as `*.env.pre-1774`
   first, restarting the unit and receipting it (`journalctl` + the unit's own
   receipt + `pg_stat_activity.usename`):
   `node27-download.env` → `node27-ingest.env` →
   `node27-timeseries-compression.env` + `node27-cold-residency.env` →
   `node27-timeseries-retention.env`.
7. Redacted `grep` of `/home/nwm/NWM/infra/env/*.env`: no `nhms:` DSN user and
   no `PGUSER=nhms` outside `node27-timeseries-compression-replay.env` and
   `node27-archive-rebuild-drill.env`.

### 9.5 Rollback

Restore the unit's `*.env.pre-1774` file and restart it. Ownership stays with
`nhms_ingest_rw` and that is fine: `nhms` is a superuser and is unaffected by
not owning the relations. There is no ownership rollback step, and none is
needed.

### 9.6 Re-run after every migration — mandatory

A migration runs as `nhms` and creates its tables owned by `nhms`. Until the
provision script is re-run:

- ingest can still read and write them (default privileges), so nothing breaks
  visibly;
- but their `ANALYZE` is skipped with a warning, i.e. the #1643/#1468 guard
  silently stops covering those tables;
- and if the migration created a **hypertable**, the drift is not a warning at
  all: `compress_chunk` and `drop_chunks` refuse outright with `must be owner of
  hypertable`, so the compression and retention lanes **fail** on it rather than
  degrading. Nil today only because both lanes hard-filter to the two existing
  hypertables (`scripts/node27_timeseries_retention.py:166`) — that is a property
  of those filters, not of the grants;
- and the audit reports the owner drift.

So: **after every `migration_apply` on node-27, run
`bash scripts/node27_provision_write_roles.sh` and confirm the audit is clean.**
The full-mode audit exits 3 on drift precisely so this cannot be forgotten
quietly.

**And run the audit-only invocation BEFORE every superuser-write session too**
— a migration apply, a seed, a replay `pg_restore`:

```bash
docker exec -i nhms-db psql -U nhms -d nhms -X -v ON_ERROR_STOP=1 \
  -v do_roles=off -v do_ownership=off -v do_audit=on -v strict_audit=on \
  < db/roles/node27_write_roles.sql
```

Until `000064` (#2048) has run on node-27, the `flood` CHECKs make this
command's strict audit red on `jsonb_typeof`; use the pinned source instead
(`e340dbc10`'s roles SQL; see the `jsonb_typeof` entry of the §9 allow-list
and #2048's `tasks.md` §5).

An audit is **detection**, and a planted rule, trigger or column `DEFAULT` fires
on the *next* superuser write — which is the session you are about to open.
Running it only afterwards means the first thing it can detect has already
executed as `nhms`. This invocation is also the only one that can red on a
revoked `nhms_cold` grant, a dropped event trigger, a re-granted TEMP or a
re-granted schema `CREATE` (the phased runs re-issue the first three before
auditing, §9.3).

Every invocation, strict or not, **prints both authoring-surface states**:
`has_database_privilege(<role>, current_database(), 'TEMP')` for the four roles,
and the schemas each write role holds `CREATE` on. Expected on a cutover
database:

```
     rolname      | create_on_schemas
------------------+-------------------
 nhms_download_rw | (none)
 nhms_ingest_rw   | (none)
```

If the strict audit names a schema there, **revoking is not the whole
remediation**: the grant is gone but anything the role authored while it held
the grant is not, and the provenance sweep does not join `pg_operator`
(measured, transcript §19.5 — an operator authored during the drift window
leaves the strict audit back at exit 0). Revoke, then look for objects owned by
the write role in that schema (`pg_proc`, `pg_operator`, `pg_type`) and for
stored expressions that reach them, before the next superuser write. Two
node-27-specific cases to expect on the first live run: a legacy
`GRANT CREATE ON SCHEMA public TO PUBLIC` (the ACL a `pg_upgrade` carries
forward — remediation is `REVOKE CREATE ON SCHEMA public FROM PUBLIC`, which is
the same finding T7's `nspacl` step looks for), and, before the cutover, the
auditing session's own `pg_temp_N` (see the next paragraph).

It runs **strict**, and that matters twice over: strict is what turns every
finding into exit 3 instead of a `WARNING` nobody reads in a scrollback, and the
TEMP and schema-`CREATE` verdicts exist only in strict mode — before the
full-mode tightening the write roles still hold TEMP through PUBLIC, which gives
them `CREATE` on the auditing session's own `pg_temp_N`, so `--roles-only` would
otherwise warn about a statement it has deliberately not run. It has two
preconditions. Full mode
must already have run on this database — before the cutover, use `--roles-only`
(non-strict) instead, whose audit deliberately does not judge a tightening that
has not happened yet. And migration `000043` must be applied: the presence leg
counts the four allow-listed triggers and reds at `4` ≠ found, so a strict audit
against a database that never had them (a fresh CI fixture, a restore taken
before `000043`) reports a security regression that is really a missing
migration. Apply the migrations first, then audit.

One consequence of the round-4 allow-list belongs here too: a migration that
starts referencing a function the allow-list does not carry makes **this**
invocation exit 3 on a perfectly legitimate catalog. That is deliberate and
fail-closed, but it must not be discovered in the maintenance window — the unit
test that derives the expected set from `db/migrations/**` is what moves the
failure to CI, and the PR's full pytest suite runs
`tests/test_node27_write_roles.py`, so a migration PR that adds a `DEFAULT`,
`CHECK`, generated column or trigger function reddens there first. If this audit ever reports
`-- not on the migration allow-list` for something a migration legitimately
introduced, extend the array in `db/roles/node27_write_roles.sql`, re-run the
unit test, and re-run this audit; do not switch to non-strict to get past it.

That is not hypothetical: T7's first `--roles-only` run reported exactly two
such names, `pg_catalog.int8` and `pg_catalog.jsonb_typeof` (§9.1, §9.3; the
latter was later retired with the `flood` `CHECK`s by `000064`, #2048). The
procedure that closed them is the procedure to repeat. **Find the authoring
migration first**, and the finding falls into one of two cases:

1. the migration is in `db/migrations` — extend `_MIGRATION_ALLOW_LIST` **and**
   the derivation in `tests/test_node27_write_roles.py` so the tree re-derives
   the name (the equality assertion means a name added to the tuple alone is
   still red), then the SQL array;
2. the migration is in `public.schema_migrations` but **not** in the repository
   — check with
   `psql -U nhms -d nhms -Atc "SELECT version FROM public.schema_migrations ORDER BY 1"`
   against `ls db/migrations`. Then add the name to `_LEDGER_ALLOW_LIST` (empty
   since #2048) with a reason that names the migration file, and file the
   repo/production drift separately; it is a real finding of its own. Prefer
   repairing that drift forward, as `000064` did for `jsonb_typeof`: a ledger
   version with no file is already refused by `packages/common/migrate.py`
   unless it is listed in `RETIRED_LEDGER_VERSIONS`.

There is no third case. A name whose authoring migration cannot be identified in
either place is **not** a list-extension candidate — it is the finding the sweep
exists to make, and it is investigated as a planted expression.

## Rollback (unit-level, not data-level)

Two lanes remain: terminal-chunk compression (§4) and DB retention (§8).
Rollback is unit-level — disable the timers. Every receipt already on disk
stays as historical evidence.

```
systemctl --user disable --now nhms-node27-timeseries-compression.timer
systemctl --user disable --now nhms-node27-timeseries-retention.timer
```

Both timers are in the daily resource-governance audit's unit inventory (#3593):
while one is disabled across the audit's tick (04:10 UTC) the audit reports
`SYSTEMD_TIMER_NOT_ENABLED` and mails, once a day, until it is enabled again.
A rollback that is meant to last goes with a PR that lists the timer in
`NOT_EXPECTED_UNITS` of `scripts/node27_resource_governance.py`, with the reason.

Notes:

- **Retention rollback means "stop deleting more" and nothing else.** With
  the archive gate `disabled` (§8.4 — the only mode the runner accepts)
  chunks are dropped with no archive backstop and no restore lane, so no
  rollback recovers what a tick already dropped. The two levers are
  `NODE27_TIMESERIES_RETENTION_ENFORCE=0` in the deployed env file and
  disabling the timer above; use both when the box must stop immediately,
  since the timer lane obeys only the env file (§8.1 step 3).
- **Deleting the `NODE27_TIMESERIES_RETENTION_ARCHIVE_GATE=disabled` line is
  NOT a rollback.** Since #1370 an absent or non-`disabled` value is
  `RETENTION_CONFIG_INVALID`: the unit exits 2 every tick and publishes no
  receipt. That is a permanently failing unit, not a safe state.
- Compression rollback is the decompress procedure in §4.3 — reversible and
  data-preserving, unlike retention.
- The retired archive lane has no rollback surface left: its runners,
  wrappers, units and env templates were deleted in #1370. Its receipts under
  `docs/runbooks/receipts/tier-node27-timeseries-storage/**` are the
  historical evidence chain — do not delete them, and do not expect any
  procedure in this runbook to regenerate them.
