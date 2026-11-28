# Residue of the sweep (task 11.2)

Every line outside history where the codename (`node22`, `node-22`, `node 22`) or its shorthand stands
alone, after the last slice, filed under a class of `design.md` §3 and of the requirement "Live text
names the compute role and keeps the codename for names". Generated on 2026-11-28 from the tree of
the commit that archives this change, with the occurrence rules of `narration_count.py`; lines whose
codename is part of a longer name (`name`) are not listed. Line numbers are those of that commit.
In the lists the backtick of the quoted text is written as an apostrophe.

No line is unexplained.

The class lists are the output of `residue.py --md` in this directory (rules in its `classify`;
judgements made by reading in `residue-manual.tsv`, repeated in the table below).

The other active change of `design.md` §7 (`fix-node22-keliya-forecast-output-recompute`) was removed in
slice 10.3 on the owner's decision of 2026-11-28; none of its lines remain. Of the three documents the
Non-Goals leave, one carries a line (`docs/governance/GOVERNANCE_8_FINAL_EVIDENCE_MAP.md`, listed below);
the two reach-geometry pages carry none.

| Class | bare | quoted | shorthand only |
|---|---|---|---|
| a persisted or compared value | 11 | 0 | 0 |
| a sentence that defines the codename or mentions the word (also a name the counter reads as bare) | 5 | 15 | 2 |
| a test's own input, expected value or pinned text | 11 | 0 | 0 |
| text of an applied migration | 3 | 0 | 0 |
| the topology gate's match vocabulary (also where a finding text lists the names it matches) and the synthetic sentences its tests feed it | 187 | 0 | 0 |
| a statement about the retired host | 191 | 0 | 0 |
| a dated observation inside a live page | 55 | 0 | 1 |
| a page whose opening declares the whole document not current (not live text) | 10 | 0 | 0 |
| a scenario title (a key of the spec tooling) | 9 | 0 | 0 |
| a requirement title about the retired host or its database | 4 | 0 | 0 |
| left by this change's Non-Goals (a historical page with no inbound reference; not live text) | 1 | 0 | 0 |
| **total** | **487** | **15** | **3** |

Two classes are not in the requirement's list because the requirement is about live text: a page
whose opening declares the whole document not current, and the historical page the Non-Goals leave.
The topology gate skips the first for the same reason.

The gate's finding texts say "the compute role (node-22 / w3 / w2)": the role is named by its term, and
the parenthesis lists the names the gate matches. That is a mention of the vocabulary, filed with it.

How a line gets its class:

- **By form**: the path (applied migrations, the gate's vocabulary files and its tests' strings, the
  two pages declared not current, the evidence schema), a spec heading (`#### Scenario:`,
  `### Requirement:`), the retired-host phrase ("the retired node-22 host", 原 node-22 主机) or a fact
  of that host on the line (`:55433`, `3.12.7`, `210.77.77.22`), a date on the line, a string literal
  in a test.
- **By reading**: the 37 judgements of the table below, each made in its page. Three of them
  are worded as current and carry their date or stand under a dated measurement: two "当前…口径
  （2026-07-18）" headers and one "结论：node-22 当前…" under the measurement of 2026-09-14.

## Not matched by the counter

A bare "22" that the counter's shorthand pattern does not match:

- `openspec/specs/qhh-latest-product-identity/spec.md`, scenario title "Matching 22 and 27 evidence": the
  bare "22" stands for the compute role. A scenario title (key); the text under it names the role
  since this slice.
- `docs/runbooks/two-node-deployment-overview.md`, lines 10 ("22 = writer / DB mutation") and 23
  ("§5.1 22 compute"): a page whose opening declares the whole document not current.

## Lines classed by reading

| File | Text on the line | Class | How it was judged |
|---|---|---|---|
| `docs/ForcingReplace/CMFD 建模资产向 IFSGFS Direct-Grid 的安全迁移.md` | `当时 13 模型历史基线` | dated | a historical baseline ("当时"), dated by the page's 2026-07-18 header |
| `docs/runbooks/production-ops/gateway-and-services.md` | `\| node-22 '/volume/nwm/Basins'` | dated | table under "2026-08-22 实测" |
| `docs/runbooks/production-ops/gateway-and-services.md` | `\| node-22 '/ghdc/data/nwm/Basins'` | dated | table under "2026-08-22 实测" |
| `docs/runbooks/production-ops/gateway-and-services.md` | `在 node-22 运行` | dated | list under "2026-06-22 现场验证（历史）"; pinned verbatim by a test |
| `docs/runbooks/production-ops/gateway-and-services.md` | `- node-22 diagnostic API` | dated | list under "2026-06-22 现场验证（历史）" |
| `docs/runbooks/production-ops/gateway-and-services.md` | `- node-22 '/ghdc/data/nwm/object-store'` | dated | list under "2026-06-22 现场验证（历史）" |
| `docs/runbooks/production-ops/known-issues-state-index.md` | `node-22 detached worktree` | dated | "实测记录" of 2026-09-02 |
| `docs/runbooks/production-ops/known-issues-state-index.md` | `node-22 活树的` | dated | measurement of 2026-09-14 (#1953) |
| `docs/runbooks/production-ops/known-issues-state-index.md` | `结论：node-22 当前` | dated | conclusion of the 2026-09-14 measurement |
| `docs/runbooks/production-ops/known-issues-state-index.md` | `node-22 上这个 oneshot` | dated | the two runs of the 2026-09-14 measurement |
| `docs/runbooks/production-ops/operating-scope.md` | `- node-22 Slurm Gateway process is active` | dated | list under "2026-06-22 verification found" |
| `docs/runbooks/production-ops/operating-scope.md` | `- node-22 scheduler registry` | dated | retirement record of §7.1 (2026-08-07) |
| `docs/runbooks/production-ops/file-provider-refresh.md` | `node-22 的 user-systemd mount namespace` | dated | "2026-07-18 所见" on the next line; not re-tested on w3 |
| `docs/runbooks/production-ops/artifacts-and-storage.md` | `node-22 的 '/ghdc/data/nwm/object-store'` | dated | "2026-09-10 实测" on the next line, with the w3 reading beside it |
| `docs/runbooks/production-ops/artifacts-and-storage.md` | `node-22 实测 'stat` | dated | 2026-09-14 on the line before |
| `docs/runbooks/failed-basin-retry.md` | `observed on the production node-22 scheduler` | dated | section "observed 2026-07-29" |
| `docs/runbooks/failed-basin-retry.md` | `measured on node-22` | dated | 2026-08-18 on the next line, with the w3 reading beside it |
| `docs/runbooks/tier-node27-timeseries-storage.md` | `product-regeneration horizon; node-22` | dated | incident of 2026-08 |
| `docs/spec/03_database_design.md` | `真正在 node-22 上跑的` | dated | measurement of 2026-09-02 on the line before |
| `infra/env/README.md` | `also exists on the node-22 **login host**` | dated | reading of 2026-09-02 (same list) |
| `infra/env/README.md` | `'/ghdc/data/nwm/object-store' on node-22 is an NFSv4.2 mount` | dated | "measured 2026-09-10" on the next line, with the w3 reading beside it |
| `infra/env/README.md` | `node-22: '/ghdc' 755 root:root` | dated | "Measured 2026-09-10" on the line before |
| `infra/env/README.md` | `At classification time the live node-22` | dated | the table's title carries the date 2026-10-16 |
| `openspec/glossary.md` | `Retired spellings, not to be written again` | defines | the glossary lists the spellings it retires |
| `openspec/glossary.md` | `A hyphenated compound of the codename in prose` | defines | the glossary's rule on compounds, quoting two |
| `openspec/specs/node22-unit-failure-alert/spec.md` | `'node22/**' contain none` | defines | a path glob in code font (a name; the counter reads the glob as bare) |
| `openspec/specs/production-ops-readiness/spec.md` | `"node-22" means in it or in its pages` | defines | the banner scenario speaks of the word |
| `scripts/node27_autopipeline.py` | `"node-22",` | value | member of a forbidden-host set |
| `scripts/node27_autopipeline.py` | `"node22",` | value | member of a forbidden-host set |
| `services/orchestrator/file_orchestration_migration.py` | `"node22",` | value | member of a forbidden-host set |
| `services/orchestrator/file_orchestration_migration.py` | `"node-22",` | value | member of a forbidden-host set |
| `tests/test_node22_unit_failure_alert.py` | `'node22/**'` | defines | a path glob in code font (a name) |
| `openspec/specs/production-topology-contract/spec.md` | `and its shorthand ('22 节点'` | defines | the requirement names the codename and its shorthand |
| `openspec/specs/production-topology-contract/spec.md` | `the codename, and the retired node-22 host` | defines | the glossary scenario lists the terms |
| `services/orchestrator/file_orchestration_migration.py` | `source: str = "node22:55433"` | value | the receipt source default (design.md §3) |
| `docs/ForcingReplace/CMFD 建模资产向 IFSGFS Direct-Grid 的安全迁移.md` | `当前规模口径（2026-07-18）` | dated | labelled "current" as of its own date, 2026-07-18: a snapshot of that day |
| `docs/forcing数据处理流程与rSHUD一致性说明.md` | `当前生产口径（2026-07-18）` | dated | labelled "current" as of its own date, 2026-07-18: a snapshot of that day |

## A persisted or compared value (11)

`config/calibration_overrides.yaml`

- 30: `emits no warning, and still produces NaN.  Measured on node-22 with an`

`schemas/examples/timeseries_compression_live_evidence.example.json`

- 1613: `"node22": 0,`

`schemas/timeseries_compression_live_evidence.schema.json`

- 302: `"required": ["migration_apply", "decompress", "compression_dry_run", "compression_enforce", "compression_service_activation", "retention", "drill",...`
- 307: `"drill": {"const": 0}, "role": {"const": 0}, "node22": {"const": 0},`

`scripts/node27_autopipeline.py`

- 227: `"node-22",`
- 228: `"node22",`

`scripts/node27_timeseries_compression_live_evidence.py`

- 252: `"node22": 0,`

`scripts/node27_timeseries_compression_supervisor.py`

- 126: `"node22": 0,`

`services/orchestrator/file_orchestration_migration.py`

- 62: `"node22",`
- 63: `"node-22",`
- 1337: `source: str = "node22:55433",`

## A sentence that defines the codename or mentions the word (22)

`AGENTS.md`

- 29 (quoted): `- 'node-22' / 'node22' 是计算角色的历史代号：脚本名、unit 名、env key、receipt schema id、规格名里的它指计算角色，不改名；散文里不把它当地点用。用词见 'openspec/glossary.md' 的 Topology terms。存储布局、...`

`CLAUDE.md`

- 29 (quoted): `- 'node-22' / 'node22' 是计算角色的历史代号：脚本名、unit 名、env key、receipt schema id、规格名里的它指计算角色，不改名；散文里不把它当地点用。用词见 'openspec/glossary.md' 的 Topology terms。存储布局、...`

`docs/governance/ROLE_BOUNDARY.md`

- 23 (quoted): `applies to both hosts. 'node-22' / 'node22' is the codename of the compute role`

`docs/runbooks/current-production-ops.md`

- 12 (quoted): `存储、Slurm、部署与冷启动见同一文档的其余各节。'node22' / 'node-22' 是计算角色的代号，留在脚本名、unit 名、`

`docs/runbooks/node22-control-plane-manual-recovery.md`

- 6 (quoted): `本文的任何命令都**不得**在那台主机上执行。'node22' 是计算角色的代号，留在本文的文件名、slug、脚本名和 unit 目录名里。`

`docs/runbooks/w2-w3-compute-topology.md`

- 6 (quoted): `适用范围：承载 NHMS **计算角色**的两台 LAN 主机 w3、w2。仓库里的 'node-22' / 'node22'`

`instructions/agents/shared.md`

- 23 (quoted): `- 'node-22' / 'node22' 是计算角色的历史代号：脚本名、unit 名、env key、receipt schema id、规格名里的它指计算角色，不改名；散文里不把它当地点用。用词见 'openspec/glossary.md' 的 Topology terms。存储布局、...`

`openspec/glossary.md`

- 37 (quoted): `| 'node22', 'node-22' (codename) | The codename of the compute role inside identifiers: script, unit and module names, env keys, receipt schema i...`
- 40 (shorthand): `- Retired spellings, not to be written again: "22 节点", "22 侧", "22-node", "22 compute-control",`
- 42: `- A hyphenated compound of the codename in prose ("node-22-local", "node-22-only") is narration,`

`openspec/specs/node22-unit-failure-alert/spec.md`

- 37: `- **AND** the gateway unit and 'node22/**' contain none`

`openspec/specs/node22-unit-tracking/spec.md`

- 9 (quoted): `The repository SHALL track under 'infra/systemd/node22/' byte-exact copies of seven deployed files. Six are recorded in 'docs/runbooks/receipts/202...`

`openspec/specs/production-ops-readiness/spec.md`

- 326: `"node-22" means in it or in its pages: the runbook and its pages name the`

`openspec/specs/production-topology-contract/spec.md`

- 230 (quoted): `'node-22' and 'node22' SHALL remain the codename of the compute role in`
- 309 (quoted): `compute node, or a host name ('w3', 'w2') where the particular host matters. The codename ('node22',`
- 310 (shorthand): `'node-22', also written 'node 22') and its shorthand ('22 节点', '22-node', '22 compute-control')`
- 327: `node, the host names 'w3' and 'w2', the codename, and the retired node-22 host`

`tests/test_entropy_audit_topology_db_boundary.py`

- 1 (quoted): `"""Topology guardrails: the ''node-22''/node-27 database boundary (#1823 partition).`
- 3 (quoted): `Active drift categories, node-27 reading an active primary of ''node-22'', the`

`tests/test_node22_unit_failure_alert.py`

- 497: `# a measured fact rather than a vacuous one (spec: gateway and 'node22/**').`

`tests/test_node22_unit_tracking.py`

- 14 (quoted): `name is neither a file under 'node22/' nor a manifest entry. The receipts are`
- 370 (quoted): `# --- (c) 'node22/' copies equal the receipt ------------------------------------`

## A test's own input, expected value or pinned text (11)

`tests/test_file_orchestration_migration.py`

- 189: `assert receipt["source"] == "node22:55433"`
- 1829: `with pytest.raises(ValueError, match="node-22"):`

`tests/test_gateway_reconcile_writer_receipts.py`

- 79: `"node-22-operator",`

`tests/test_journal_root_lane_adoption.py`

- 172: `"node-22-operator",`

`tests/test_node22_entrypoint_invariant.py`

- 439: `assert "node-22" not in text`
- 532: `for term in ("node-22", "3.12.7", "#1831", "不要", "'uv'"):`
- 540: `assert "node-22 例外" not in text, f"{relative}: the retired node-22 3.12.7 exception block is back"`
- 664: `"原 node-22 主机 '210.77.77.22' 已退出 NWM 计算",`

`tests/test_node22_entrypoint_invariant_python_scan.py`

- 243: `assert "- 'python -m services.slurm_gateway' 在 node-22 运行。" in text`

`tests/test_node22_unit_failure_alert.py`

- 71: `SENDER = "NHMS Node-22 Alert <alerts@example.invalid>"`

`tests/test_role_boundary_static.py`

- 467: `assert "node-22 是纯计算 / Slurm / SHUD / artifact producer" in two_node_overview`

## Text of an applied migration (3)

`db/migrations/000035_qhh_display_coverage_materialization.sql`

- 13: `-- row for the run. node-22 (no migration applied) keeps the CTE path unchanged.`
- 45: `'optional and node-27-local (node-22 keeps the CTE path).';`

`db/migrations/000061_forcing_station_timeseries_narrow_expand.sql`

- 29: `--       producer's rows over the node-22 -> node-27 handoff unchanged).`

## The topology gate's match vocabulary (also where a finding text lists the names it matches) and the synthetic sentences its tests feed it (187)

`scripts/governance/entropy_audit/check_topology.py`

- 94: `"(node-22 / w3 / w2)"`
- 97: `"An active topology surface describes the compute role (node-22 / w3 / w2) as the "`
- 101: `"State that the compute role (node-22 / w3 / w2) is compute/Slurm/artifact producer "`
- 133: `"Local PostgreSQL of the compute role (node-22 / w3 / w2) or rollback mirror lacks "`
- 138: `"(node-22 / w3 / w2), port :55433, or a rollback mirror of the retired node-22 host "`
- 142: `"State that the compute role (node-22 / w3 / w2) uses no local PostgreSQL: w3 / w2 "`
- 143: `"run none, and the local PostgreSQL of the retired node-22 host (:55433) is historical and "`

`scripts/governance/entropy_audit/topology_context_rules.py`

- 66: `"node-22 checkout",`
- 67: `"node22 checkout",`
- 68: `"node-22 compute",`
- 273: `"use node-22 local postgresql",`
- 274: `"connect to node-22 local postgresql",`
- 275: `"query node-22 local postgresql",`
- 276: `"read node-22 local postgresql",`
- 281: `"使用 node-22",`
- 282: `"连接 node-22",`
- 283: `"查询 node-22",`
- 295: `or "node-22 historical postgresql" in normalized`
- 296: `or "historical postgresql listener on node-22" in normalized`
- 338: `"explicit node-22 dsn",`
- 442: `or "node-22 local postgresql" in normalized`
- 443: `or "postgresql listener on node-22" in normalized`
- 457: `or "node-22 local postgresql" in normalized`
- 458: `or "node-22 local postgres" in normalized`
- 459: `or "historical postgresql listener on node-22" in normalized`
- 460: `or "postgresql listener on node-22" in normalized`
- 708: `"help=\"explicit node-22",`

`scripts/governance/entropy_audit/topology_predicates.py`

- 4: `predicates over a single line or clause: normalization, node-22 / database /`
- 73: `def _topology_rewrite_compute_hosts(line: str, name: str = "node-22") -> str:`
- 353: `node22 = r"node[-_ ]?22"`
- 358: `rf"\s+(?:or|nor)\s+{node22}\s+{access_noun}[\s.。!！?？\"']*",`
- 377: `# #1707: node-22 + "mirror" alone is not drift - the state-index file mirror is a`
- 387: `# token (node-22 + mirror + rollback + db token stays a finding).`

`tests/entropy_audit_helpers.py`

- 499: `reason: current node-22/node-27 production authority`

`tests/test_entropy_audit_retired_paths.py`

- 510: `Current NHMS production says node-22 is the active database writer.`
- 511: `Operators should connect to node-22 local PostgreSQL on :55433 for current checks.`
- 590: `"Current NHMS production says node-22 is the active DB writer for hydro/met state.\n",`
- 597: `"Use node-22 local PostgreSQL on :55433 for current production state checks.\n",`

`tests/test_entropy_audit_scan_boundaries.py`

- 36: `"Current NHMS production says node-22 is the active database writer.\n",`
- 72: `node-22 writes DB state.`
- 74: `Use node-22 local PostgreSQL on :55433 for current checks.`
- 101: `assert "node-22 writes DB state" in lines[line_no - 1]`
- 139: `Current NHMS production says connect to node-22 local PostgreSQL at`

`tests/test_entropy_audit_topology_authority.py`

- 40: `"node-22 本地 scratch mirror 的机器；node-22 本身 DB-free，recalibration 模式只写",`
- 63: `"source — the pass receipts and journal live on node-22 private storage it cannot reach, and "`
- 77: `"    node-22-local scratch mirror -- in one invocation.",`
- 79: `"NFS canonical index and the node-22-local ''/scratch'' mirror, and it is",`
- 83: `"node-22 mirror 的 CI scrollback 缓冲区调大到 5000 行",`
- 97: `"After a successful q_down publish for '(source, cycle)', the publisher on node-22 SHALL "`
- 108: `"node-22 的对象存储 copyback 镜像沿用 temp-tree + 回滚 拷贝模式",`
- 109: `"the node-22 object-store rollback mirror copies canonical products only",`
- 129: `"Rollback drill still points at the node-22 mirror on :55433 for current state.",`
- 130: `"Operators should connect to node-22 local PostgreSQL mirror for current DB checks.",`
- 131: `"Export N22_DSN before running the node-22 mirror sync.",`
- 132: `"Pass owner-only --node22-dsn-file to the node-22 mirror helper.",`
- 133: `"Current runbook: run the node-22 rollback mirror before node-27 ingest.",`
- 134: `"Current runbook: run the node-22 roll-back mirror before node-27 ingest.",`
- 135: `"当前手册：node-27 ingest 前先跑 node-22 回滚 mirror。",`
- 136: `"node-22 hosts the active primary postgresql mirror, and that subsystem is DB-free.",`
- 137: `"The node-22 rollback mirror is DB-free and takes no DB handle.",`
- 138: `"node-22 本地库通过 mirror 实时同步给 node-27，生产查询直接读取该镜像",`
- 139: `"node-22 hosts the warm standby that mirrors production writes from node-27",`
- 140: `"node-22's local instance mirrors node-27 and is queried when the primary is busy",`
- 141: `"Operators roll back via the node-22 mirror on demand",`
- 142: `"State was rolled back from the node-22 mirror last cycle",`
- 143: `"node-27 ingest 前先从 node-22 mirror 回退",`
- 144: `"node-22 hosts a read replica that mirrors production writes from node-27",`
- 145: `"node-22 的从库通过 mirror 对外提供读服务",`
- 146: `"node-22 的备库通过 mirror 同步给 node-27",`
- 150: `"node-22 的主库通过 mirror 同步给 node-27",`
- 153: `"Operators still hit the node-22 local pg for current state.",`
- 154: `"node-22 本地 pg 仍是当前查询入口",`
- 155: `"node-22 本机 pg 仍是当前查询入口",`
- 156: `"node-22 本地 postgresql 仍是当前查询入口",`
- 157: `"node-22 本机 postgresql 仍是当前查询入口",`
- 158: `"Set NODE22-URL before running the node-22 mirror sync.",`
- 159: `"Pass node22_dsn_file=/owner-only/path to the node-22 mirror helper.",`
- 162: `"Run the node-22 rollback mirror database sync before node-27 ingest.",`
- 165: `"The node-22 object_store rollback mirror also syncs its production database to node-27.",`
- 166: `"node-22 object_store rollback mirror still exposes :55433 for current reads",`
- 214: `In the node-22 checkout root:`
- 240: `parser.add_argument("--node22-url", help="Explicit node-22 mirror DSN")`
- 259: `"Current NHMS production says node-22 is the active database writer.\n",`
- 263: `"Current NHMS production says node-22 is the active database writer.\n",`
- 267: `"Current NHMS production says node-22 is the active database writer.\n",`
- 285: `### Requirement: node-22 is the active database writer.`
- 316: `Description=Current NHMS production says node-22 is the active database writer.`
- 334: `Description=Current NHMS production says node-22 is the active database writer.`
- 355: `Current NHMS production says node-22 is the active database writer.`
- 356: `Operators should connect to node-22 local PostgreSQL on :55433.`
- 380: `Current NHMS production says node-22 is the active database writer.`
- 381: `Operators should connect to node-22 local PostgreSQL on :55433.`
- 405: `reason: current node-22/node-27 production authority`
- 411: `# Node-22 legacy bring-up`
- 415: `Current NHMS production says node-22 is the active database writer.`
- 416: `Operators should connect to node-22 local PostgreSQL on :55433.`
- 448: `reason: current node-22/node-27 production authority`
- 453: `# Node-22 legacy bring-up`
- 457: `Current NHMS production says node-22 is the active database writer.`
- 458: `Operators should connect to node-22 local PostgreSQL on :55433.`
- 495: `reason: current node-22/node-27 production authority`
- 503: `Current NHMS production says node-22 is the active database writer.`
- 504: `Operators should connect to node-22 local PostgreSQL on :55433.`
- 548: `# QHH node-22 business bring-up`
- 550: `Current NHMS production says node-22 is the active database writer.`
- 551: `Operators should connect to node-22 local PostgreSQL on :55433.`
- 564: `reason: current node-22/node-27 production authority`
- 572: `Current NHMS production says node-22 is the active database writer.`
- 573: `Operators should connect to node-22 local PostgreSQL on :55433.`
- 625: `reason: current node-22/node-27 production authority`
- 633: `Current NHMS production says node-22 is the active database writer.`
- 634: `Operators should connect to node-22 local PostgreSQL on :55433.`
- 773: `Current NHMS production says node-22 is the active database writer.`
- 774: `Operators should connect to node-22 local PostgreSQL on :55433.`

`tests/test_entropy_audit_topology_db_boundary.py`

- 39: `"Current production readiness runs without node-22 DB access to any active primary database writer.",`
- 40: `"Current display readiness runs without querying an active node-22 database writer.",`
- 43: `"No production env/unit/DB mutation or node22 access.",`
- 44: `"without database mutation or node-22 access.",`
- 45: `"No DB mutation nor node22 access.",`
- 46: `"without production database writes or node-22 access.",`
- 54: `Current NHMS production says node-22 is the active database writer.`
- 55: `Operators should connect to node-22 local PostgreSQL on :55433 for active DB checks.`
- 90: `node-27 reads node-22 active primary database for display readiness.`
- 134: `{"limits": ["No production env/unit/DB mutation or node22 access."]},`
- 169: `"node22 is the active DB writer.",`
- 170: `"No doubt: node22 is the active DB writer.",`
- 171: `"No safeguards against node22 DB mutation.",`
- 172: `"No production env/unit/DB mutation or node22 access node22 is the active DB writer.",`
- 203: `"No production env/unit/DB mutation or node22 access.",`
- 204: `"node22 is the active DB writer.",`
- 231: `Do not use node-22 as the active database writer.`
- 232: `node-22 is the active database writer.`
- 233: `Do not use node-22 local PostgreSQL on :55433 for current checks.`
- 234: `Use node-22 local PostgreSQL on :55433 for current checks.`
- 258: `node-22 writes DB state.`
- 260: `node-22 hosts active primary PostgreSQL.`
- 263: `node-22 writes PG state.`
- 264: `node-22 是当前主库。`
- 280: `node-22 is the active`
- 299: `node-22`
- 302: `| node-22 |`
- 569: `node-22 local PostgreSQL :55433 is historical, do-not-connect for current NHMS`
- 571: `The archived node-22 rollback mirror is compatibility-only, requires explicit`
- 586: `"Current NHMS production says node-22 is the active database writer on :55433.\n",`
- 590: `"Current NHMS production says node-22 is the active database writer on :55433.\n",`
- 608: `node-22 local PostgreSQL :55433 is historical, do-not-connect for current NHMS`
- 627: `node-22 local PostgreSQL :55433 is historical and archived.`
- 645: `node-22 local PostgreSQL :55433 is historical and do not connect for current NHMS production.`
- 663: `node-22 local PostgreSQL :55433 is historical and do-not-connect, but not archived or stopped yet.`
- 683: `Initial context before #836/#837: the historical do-not-connect node-22`
- 708: `> do not treat node-22 '210.77.77.22:55433' as current display DB config;`
- 714: `Current NHMS production says node-22 is the active database writer.`
- 740: `# Node-22 Historical DB Retirement Runbook`
- 743: `node-22 ':55433', archived and stopped as rollback-only state.`
- 747: `Use node-22 local PostgreSQL on :55433 for current production state checks.`
- 774: `Compatibility-only archived node-22 rollback mirror requires explicit DSN via`
- 794: `"The archived node-22 rollback mirror is compatibility-only, requires explicit DSN via "`
- 813: `"Compatibility-only archived/stopped node-22 rollback mirror requires explicit DSN via "`
- 828: `"Current runbook: run the archived node-22 rollback mirror before node-27 ingest.\n",`
- 943: `"Current NHMS production says node-22 is the active database writer.",`
- 967: `"Use node-22 local PostgreSQL on :55433 for current checks; connect to {h} local PostgreSQL.",`
- 973: `"node-22 local PostgreSQL on :55433 is historical, do-not-connect, archived and stopped; "`
- 997: `"node-22 local PostgreSQL on :55433 is historical, do-not-connect, archived and stopped.",`
- 1050: `("{h} is up", " node-22  is up"),`
- 1051: `("jobs run on {h}", "jobs run on  node-22 "),`
- 1052: `("jobs run on {h}.", "jobs run on  node-22 ."),`
- 1053: `("Slurm runs on ({h}) only", "Slurm runs on ( node-22 ) only"),`
- 1054: `("ssh '{h}' first", "ssh ' node-22 ' first"),`
- 1055: `("alias nwm-{h} reaches it", "alias nwm- node-22  reaches it"),`
- 1056: `("当前生产{h}是主库", "当前生产 node-22 是主库"),`
- 1057: `("当前生产 {h} 是主库", "当前生产  node-22  是主库"),`
- 1058: `("{h}: control host", " node-22 : control host"),`
- 1059: `("{h} - the control host", " node-22  - the control host"),`
- 1079: `assert _rewrite_compute_hosts(line) == " node-22  run Slurm"`
- 1083: `assert _rewrite_compute_hosts("w3, w2 run Slurm") == " node-22 ,  node-22  run Slurm"`
- 1178: `"#### Scenario: A node-22 database-writer claim is flagged",`
- 1187: `("the {r} is up", "the  node-22  is up"),`
- 1188: `("{r}是主库", " node-22 是主库"),`
- 1189: `("{r} w3", " node-22 "),`
- 1190: `("{r} w3 / w2", " node-22 "),`
- 1191: `("the {r} (w3 / w2) is up", "the  node-22  ( node-22 ) is up"),`
- 1201: `assert _rewrite_compute_hosts(f"{spelling(term)} is up") == " node-22  is up"`
- 1206: `assert _rewrite_compute_hosts(f"docs/{term}/x.md") == "docs/ node-22 /x.md"`
- 1210: `assert _rewrite_compute_hosts("no compute host is named here") == "no  node-22  is named here"`
- 1279: `"Current NHMS production says node-22 is the active database writer.",`
- 1391: `("A node-22 database-writer claim is flagged", DB_WRITER_CHECK),`
- 1404: `("node-22", *TERMS_AND_HOSTS),`

## A statement about the retired host (191)

`AGENTS.md`

- 30: `- 原 node-22 主机（'210.77.77.22'）自 2026-11-23 起退出 NWM 计算，仅作 rollback archive：不要在其上跑 NWM 作业；本机 :55433 已 archived/stopped，**不要连**。`
- 83: `- 原 node-22 主机上的 '.venv' 是 #1831 留下的 Python 3.12.7，已不是活动环境：**不要**在那台主机上运行任何 'uv' 命令；回滚到它须有新的、明确的运维决定并单独立 issue。`

`CLAUDE.md`

- 30: `- 原 node-22 主机（'210.77.77.22'）自 2026-11-23 起退出 NWM 计算，仅作 rollback archive：不要在其上跑 NWM 作业；本机 :55433 已 archived/stopped，**不要连**。`
- 83: `- 原 node-22 主机上的 '.venv' 是 #1831 留下的 Python 3.12.7，已不是活动环境：**不要**在那台主机上运行任何 'uv' 命令；回滚到它须有新的、明确的运维决定并单独立 issue。`

`apps/frontend/AGENTS.md`

- 18: `':55432', not the ':55433' database of the retired node-22 host referenced in the old`

`docs/VALIDATION.md`

- 126: `Observed test environment on 2026-05-16, on the retired node-22 host ('xnode'). The compute role left that`

`docs/governance/ROLE_BOUNDARY.md`

- 25: `document says "the retired node-22 host" it means '210.77.77.22' itself. Host`
- 29: `the retired node-22 host is historical, archived, and stopped as of the`

`docs/runbooks/current-production-ops.md`

- 8: `计算角色自 2026-11-23 起由 LAN 主机 'w3'（计算控制主机）和 'w2' 承载。原 node-22 主机 '210.77.77.22' 已退出 NWM 计算，`
- 13: `env key 这类标识符里；分册里带日期的现场记录和写着"原 node-22 主机"的句子说的是那台已退役的主机`
- 21: `> 没有 NWM 作业。原 node-22 主机上按 #1831 保留的 Python 3.12.7 环境已不是活动环境，那台主机上`

`docs/runbooks/display-readonly-live-mvt.md`

- 6: `> live receipt 的历史排障上下文；不要把其中原 node-22 主机的 '210.77.77.22:55433'`
- 8: `> 本机 ':55432'，原 node-22 主机的 ':55433' 是 historical PG，已 archived/stopped，`
- 25: `连 node-22 的 'nhms' 库（'210.77.77.22:55433'），`
- 52: `上的只读角色。不要复制历史 receipt 中原 node-22 主机的 '210.77.77.22:55433'；`

`docs/runbooks/node-27-bringup-checklist.md`

- 103: `'/home/ghdc/nwm/...'。原 node-22 主机的本地 PG ':55433' 是 historical`

`docs/runbooks/node22-control-plane-manual-recovery.md`

- 5: `计算角色自 2026-11-23 起由 'w3'（计算控制主机）和 'w2' 承载；原 node-22 主机 '210.77.77.22' 已退出 NWM 计算，仅作 rollback archive，`
- 8: `> **回滚提示**：原 node-22 主机上的 scheduler journal 副本停在 2026-11-23T02:34Z。回滚到那台主机不是"把定时器`
- 23: `共用：**禁止** 'uv sync' 与裸 'uv run'，系统 Python 也不是替代；原 node-22 主机上按 #1831 保留的`
- 52: `权威是 systemd unit 'nhms-compute-scheduler.service' 实际加载的那份 env 文件；原 node-22 主机的 checkout`

`docs/runbooks/production-ops/artifacts-and-storage.md`

- 802: `和 'BASINS_ROOT'，并阻断 display env、ambient libpq env、原 node-22 主机的`

`docs/runbooks/production-ops/file-provider-refresh.md`

- 679: `没有 'refresh.before'，也没有遗留的 'scheduler.before'；上一条的基线只属于原 node-22 主机。下面的演练顺序是按原主机当时的状态写的，`
- 684: `- **演练顺序**（在计算控制主机上以生产用户执行；原 node-22 主机按 #1831 决定长期保持 3.12.7，演练不再等待任何切换窗口）：timer 现在是`

`docs/runbooks/production-ops/gateway-and-services.md`

- 154: `原 node-22 主机上的生产用户无非交互 sudo（#1684，2026-08-28 记录；'w3' 上没有重测），这即是本 issue 要求的用户级等价第二控制。`
- 157: `规避 uvicorn 默认 'http="auto"' 落到原 node-22 主机当时长期保持的活动 Python 3.12.7 环境里`
- 197: `'http="h11"'——原 node-22 主机当时长期保持的活动 Python 3.12.7 环境的可选原生 httptools`

`docs/runbooks/production-ops/known-issues-pipeline.md`

- 145: `The local PostgreSQL ':55433' of the retired node-22 host is historical,`

`docs/runbooks/production-ops/overview.md`

- 45: `The retired node-22 host's historical PostgreSQL ':55433' was archived and stopped on 2026-06-29`
- 46: `and is retained only as an explicit rollback archive. Do not use the retired node-22 host's local`

`docs/runbooks/production-ops/service-bringup.md`

- 19: `不连原 node-22 主机的 DB；未显式设置 'NODE27_DOWNLOAD_CYCLE_TIME' 时自动选择 cycle：一个 cycle 的 raw`
- 81: `配置。wrapper 和 'scripts/node27_autopipeline.py' 都会把这些原 node-22 主机的旧 DB`

`docs/runbooks/tier-node27-timeseries-storage.md`

- 874: `but not a physical copy from its origin; the :55433 cluster of the retired node-22 host (archived,`

`infra/env/README.md`

- 126: `were verified read-only on the retired node-22 host 2026-09-02, the live host of that day, and read`
- 170: `On the retired node-22 host the file still carries a 'DATABASE_URL', the same superseded value:`
- 219: `the 'cn01' check above describe the retired node-22 host and were not repeated.`
- 250: `the retired node-22 host is stopped/archived and is not scheduler runtime env.`
- 515: `- Current node-27 autopipeline does not call a DB rollback mirror on the retired node-22 host and`

`infra/env/node27-download.example`

- 10: `# PostgreSQL :55433 of the retired node-22 host.`

`infra/systemd/nhms-node22-refresh-timer-health.service`

- 22: `# For the reason the refresh unit records (on the retired node-22 host,`

`infra/systemd/nhms-node22-scheduler-stall-health.service`

- 30: `# For the reason the refresh units record (on the retired node-22 host,`

`infra/systemd/nhms-scheduler-file-provider-refresh.service`

- 18: `# On the retired node-22 host, user-systemd made the filesystem root`

`instructions/agents/shared.md`

- 24: `- 原 node-22 主机（'210.77.77.22'）自 2026-11-23 起退出 NWM 计算，仅作 rollback archive：不要在其上跑 NWM 作业；本机 :55433 已 archived/stopped，**不要连**。`
- 77: `- 原 node-22 主机上的 '.venv' 是 #1831 留下的 Python 3.12.7，已不是活动环境：**不要**在那台主机上运行任何 'uv' 命令；回滚到它须有新的、明确的运维决定并单独立 issue。`

`openspec/glossary.md`

- 38: `| 原 node-22 主机 / the retired node-22 host | The machine '210.77.77.22', out of the compute role since 2026-11-23 and kept as a rollback archive. ...`

`openspec/specs/canonical-precip-copyback/spec.md`

- 39: `**Chain-exit recovery (#2076).** On every exit from '_run_cycle_chain' — normal return or raised exception — the orchestrator SHALL run the mirror ...`
- 135: `A script 'scripts/canonical_precip_copyback_backfill.py' SHALL mirror every 'canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount/' directo...`

`openspec/specs/direct-grid-readiness-evidence/spec.md`

- 59: `The platform SHALL stage the hand-assembled synthetic multi-station direct-grid evidence package (staged on the retired node-22 host, 2026-07-07) a...`
- 68: `- **THEN** the execution evidence records the executed 'shud' binary path used on the retired node-22 host (production binary, no rebuild), as iden...`
- 69: `- **THEN** the execution evidence records the Slurm/SHUD runtime host (the retired node-22 host), the pinned 'baseline_commit', and the readiness m...`

`openspec/specs/file-orchestration-journal/spec.md`

- 121: `do-not-connect PostgreSQL ':55433' of the retired node-22 host for the archived/stopped rollback`

`openspec/specs/filesystem-permission-determinism/spec.md`

- 10: `landed at '0o777 & ~umask' — so the same code produced '0o755' on the retired node-22 host (recorded 2026-08-20) and CI`

`openspec/specs/forcing-domain-handoff/spec.md`

- 12: `forcing readiness without querying the database of the retired node-22 host. The handoff MUST`
- 99: `the retired node-22 host or on 'infra/env/display.env' mirror fallback`
- 103: `The system SHALL keep any archived rollback forcing mirror path of the retired node-22 host`

`openspec/specs/node22-db-retirement-cutover/spec.md`

- 11: `the retired node-22 host; stopped on 2026-06-29, #837) only after the DB-free`
- 16: `- **WHEN** an operator attempts to retire the database of the retired node-22 host`
- 27: `- **WHEN** the historical do-not-connect ':55433' of the retired node-22 host is`
- 38: `- **WHEN** the historical do-not-connect ':55433' of the retired node-22 host is`
- 48: `the retired node-22 host, 2026-06-28)`
- 55: `- **WHEN** the historical PostgreSQL of the retired node-22 host has been stopped`
- 64: `PostgreSQL of the retired node-22 host after retirement.`

`openspec/specs/node22-env-hygiene/spec.md`

- 16: `'infra/env/README.md' SHALL contain, outside the required-key block, a table "compute.scheduler-dbfree.env live-drift classification (2026-10-16)" ...`

`openspec/specs/node22-unit-tracking/spec.md`

- 61: `- **WHEN** the systemd directory contains every manifest entry byte-identical plus the real leftovers of the retired node-22 host recorded in 'docs...`

`openspec/specs/node27-download-orchestration/spec.md`

- 24: `endpoints of the retired node-22 host such as ':55433'`
- 42: `- **AND** the historical PostgreSQL of the retired node-22 host is not read or`

`openspec/specs/production-ops-readiness/spec.md`

- 276: `historical writer topology of the retired node-22 host.`
- 307: `retired node-22 host as a current NHMS production database.`
- 309: `writer commands of the historical writer topology of the retired node-22 host`

`openspec/specs/production-scheduler-orchestration/spec.md`

- 1090: `**The inactive-model boundary.** 'exit 0' SHALL NOT be read as asserting anything about models the registry manifest marks inactive. The registry's...`
- 1096: `'operator_filters' is a mapping that a normal production pass always writes, carrying those keys at their empty defaults. **Scope-completeness SHAL...`

`openspec/specs/production-topology-contract/spec.md`

- 185: `The system SHALL treat the local PostgreSQL ':55433' of the retired node-22 host`
- 192: `- **WHEN** an operator stops the historical PostgreSQL of the retired node-22 host`
- 196: `- **AND** post-stop evidence shows no ':55433' listener on the retired node-22 host`
- 213: `reintroduce ':55433' of the retired node-22 host or '10.0.2.100:55433' as active`
- 242: `the retired node-22 host is clearly marked as historical or out of current`
- 277: `- **WHEN** a doc or spec speaks of node-22 local PostgreSQL, port ':55433', or`
- 279: `- **THEN** "node-22" there denotes the retired host '210.77.77.22', not the`
- 285: `mention the local PostgreSQL of the retired node-22 host, port ':55433', or`

`openspec/specs/real-slurm-gateway-contract/spec.md`

- 226: `WHEN the host timezone is east of UTC (the case of the retired node-22 host, UTC+8; recorded 2026-08-18) and`

`openspec/specs/runtime-evidence-and-operations/spec.md`

- 545: `- **WHEN** the reviewed phase-boundary fix is deployed to a quiescent runtime on the retired node-22 host`
- 547: `- **AND** no tracker reset, forged witness, DB connection from the retired node-22 host or forced stage marker is used`

`openspec/specs/scheduler-pass-timing-instrumentation/spec.md`

- 104: `- **WHEN** 'NHMS_SCHEDULER_TIMING_LEVEL=candidate' and a pass runs 13 basin models × 2 sources × 5 stages (the canonical workload on the retired no...`

`openspec/specs/slurm-gateway-node22-deployment/spec.md`

- 12: `written, no such service was proven on the retired node-22 host, and`

`openspec/specs/z-policy-verdict/spec.md`

- 14: `- **THEN** it records the pinned commit '3aec65755926c478e13ca7d4fea80715e4e90345' and how the audit oracle was obtained (local 'SHUD/' tree HEAD a...`

`packages/common/copyback_guard.py`

- 67: `# pass on the config of the retired node-22 host (recorded 2026-09-10), not once per cycle. That count does not`
- 311: `the retired node-22 host (measured 2026-09-10) and is a mount of the same node-27 export on ''w3''`

`packages/common/forcing_store_routing.py`

- 6: `the database of the retired node-22 host until #836/#837 retired it; the compute role now`
- 41: `#: the database of the retired node-22 host, retired by #836/#837) and one across the`

`scripts/AGENTS.md`

- 28: `the retired node-22 host. Host roles come from the hosts table in root 'CLAUDE.md';`

`scripts/canonical_precip_copyback_backfill.py`

- 10: `window when this was written (2026-09-04, on the retired node-22 host), so this must run as::`

`scripts/governance/entropy_audit/topology_context_rules.py`

- 13: `the retired node-22 host's own PostgreSQL."""`

`scripts/node22_scheduler_stall_health.py`

- 171: `# measurement on the retired node-22 host (2026-09-23, 276 terminal pass artifacts), not from the`
- 263: `# NFS mount of the retired node-22 host: 11 ms).  Reaching this bound is still a REPORTED FACT,`
- 325: `# The service is 'Type=oneshot'.  MEASURED on the retired node-22 host across a full pass (recorded 2026-09-23):`
- 337: `# service-failure verdict instead.  This value was not observed on the retired node-22 host --`

`scripts/node22_unit_drift_check.py`

- 25: `under the repo's 3.11 pin and under the 3.12.7 ''.venv'' left on the retired node-22 host alike.`

`scripts/node27_autopipeline.py`

- 454: `"DATABASE_URL must target the node-27 ingest writer, not the retired node-22 host's PostgreSQL.",`
- 2635: `"Legacy DB DSNs of the retired node-22 host are forbidden; use object-store forcing-domain handoff.",`

`scripts/node27_download_cycles.py`

- 203: `"node-27 source download must not use the retired node-22 host's PostgreSQL.",`

`services/orchestrator/AGENTS.md`

- 48: `database; the PostgreSQL ':55433' of the retired node-22 host is archived and`

`services/orchestrator/chain_stage_execution.py`

- 900: `under ''NHMS_PUBLISHED_ARTIFACT_ROOT'' was local to the retired node-22 host, the control node at the time.`

`services/orchestrator/file_journal_read_attribution.py`

- 15: `# The 2026-08-23 receipt from the retired node-22 host left three candidate mechanisms (A full-tree`

`services/orchestrator/file_orchestration_journal.py`

- 2293: `fired on the retired node-22 host was the fail-closed aggregate ''_RecordBudget'' the`
- 4169: `(4,303 files / 12.29 MiB on the retired node-22 host, recorded 2026-08-22), so reading it whole would dominate`
- 4263: `files on the retired node-22 host, recorded 2026-08-23) on every cache miss, which is the parity defect D9`
- 4271: `fixture and would be roughly two thirds at the tree sizes of the retired node-22 host (26 MB`

`services/orchestrator/file_orchestration_migration.py`

- 1806: `raise ValueError("historical export from the retired node-22 host requires --allow-historical-node22")`
- 1815: `raise ValueError("historical scheduler-state export must target the PostgreSQL of the retired node-22 host")`

`services/orchestrator/journal_scope_census.py`

- 115: `"--max-records raises it -- the retired node-22 host needed 5000000 on 2026-09-02."`
- 163: `"the live tree of the retired node-22 host needed 5000000 on 2026-09-02. Raising the budget is the "`
- 599: `which took minutes on the retired node-22 host (recorded 2026-09-17); the endorsement therefore carries the`
- 653: `''OSError'' traceback and throw away a run that took minutes on the retired node-22 host.`

`services/orchestrator/operator_action_listing.py`

- 661: `#: (''scheduler_runtime.py:1346-1350'') and was present on EVERY live evaluating pass of the retired node-22 host`
- 679: `#: switch.  Measured 2026-09-16: every live pass of the retired node-22 host carried ''[0, 12]'', the`
- 704: `the four keys at their empty defaults (measured on every live pass of the retired node-22 host`

`services/orchestrator/scheduler_evidence.py`

- 126: `#: ''model_run_evidence'' at all, so four incidents on the retired node-22 host landed as`

`services/orchestrator/scheduler_state_failure.py`

- 975: `#: ''lineage_json.output_files'' and measured 1.6-2.0 MB on the retired node-22 host (cycle`

`services/slurm_gateway/__main__.py`

- 92: `# httptools, which was live-proven broken in the Python environment of the retired node-22 host`

`tests/orchestrator_bind_reserved_job_helpers.py`

- 17: `bind accepts.  Timestamps follow the production shape of #2655 on the retired node-22 host: the`

`tests/scheduler_refresh_installer_harness.py`

- 60: `# The live install state on the retired node-22 host, byte-exact (design Context, 2026-09-25).`

`tests/test_chain_stage_poll_isolation.py`

- 3: `The retired node-22 host lost whole cohort chains to one exception escaping`

`tests/test_direct_grid_evidence_smoke.py`

- 115: `# (shud staging on the retired node-22 host); this smoke's FORC check is a fixture pre-flight only.`

`tests/test_file_journal_full_tree_budget_contract.py`

- 5: `measurement on the retired node-22 host published under`
- 354: `boundary that can be moved to reproduce locally the refusal of the retired node-22 host.`

`tests/test_file_orchestration_journal.py`

- 8698: `Mirrors the geometry seen live on the retired node-22 host (#1165): the incident file was 727 bytes`
- 14947: `stage row for all retained history (4,303 files / 12.29 MiB on the retired node-22 host), so`
- 15168: `content check — 13.18 MB across 4,375 files on the retired node-22 host per cache miss.`
- 15641: `of the retired node-22 host (26 MB by-cycle / 13 MB flat).`
- 16391: `On the retired node-22 host that was 71,213 records against a 100,000 cap that history had`
- 16533: `finish in 40 minutes against the real journal of the retired node-22 host, so the lane split is`
- 16640: `files on the retired node-22 host) and only then filters by file name.  Called once per`

`tests/test_first_cycle_initial_state_audit.py`

- 655: `every production model, which is exactly what task 5.1 would hit on the retired node-22 host.`

`tests/test_gateway_reconcile_file_cohort_identity.py`

- 167: `forever (IFS 2026071100 incident, the retired node-22 host, 2026-08-03)."""`
- 253: `# layout. Measured on the retired node-22 host (''gfs_2026080712'', issue #1749 triage): the`

`tests/test_gateway_reconcile_submitline_exact.py`

- 12: `Fixture rows mirror the production shape measured on the retired node-22 host (2026-09-27):`
- 407: `"""The rehearsal shape on the retired node-22 host: a non-''.json'' operator residue under`

`tests/test_manual_retry_failed_stage_restart.py`

- 3: `Production incident (the retired node-22 host, 2026-09-23): ''basins_hlj'' IFS 2026092212 failed only its`

`tests/test_node22_entrypoint_invariant.py`

- 511: `# 3.12.7 environment of #1831 survives only on the retired node-22 host.`
- 616: `# #3414: the retired node-22 host left NWM compute on 2026-11-23 and is a`

`tests/test_node22_manual_retry_failed_runs.py`

- 30: `# The two shapes of the motivating incident on the retired node-22 host, verbatim in geometry: the per-run row`
- 705: `# Production shape (journal of the retired node-22 host, IFS 2026092212, HLJ model): the ''_convert_<m>'' master's`
- 712: `# (convert, forcing, forecast, state_save_qc) updated_at of each cohort, as journaled on the retired node-22 host.`

`tests/test_node22_refresh_timer_health_runbook_and_env.py`

- 522: `# the retired node-22 host (systemd 255, Asia/Shanghai) it converts 'InactiveEnterTimestamp' but`
- 554: `"""'CST' is what systemd printed on the retired node-22 host (Asia/Shanghai); 'w3' prints 'UTC'.`

`tests/test_node22_refresh_timer_health_verdicts.py`

- 167: `# active ('SubState=running', measured on the retired node-22 host 2026-11-13); the ~2.7 h`

`tests/test_node22_scheduler_env_drift_table.py`

- 4: `''compute.scheduler-dbfree.env'' of the retired node-22 host lacked at classification time (#3146 has since`
- 212: `# #3146 set the key live on the retired node-22 host to the example value; the legacy alias is retired.`

`tests/test_node22_scheduler_stall_health.py`

- 25: `fixture is rebuilt from the values measured on the retired node-22 host and recorded in the`
- 225: `"""The idle geometry measured on the retired node-22 host between passes."""`
- 1990: `6185 entries were measured on the retired node-22 host, every one inside the 90-day retention`
- 2414: `# Real non-pass entries of the evidence root on the retired node-22 host.`

`tests/test_operator_action_listing.py`

- 171: `#: pass -- every live pass on the retired node-22 host measured on 2026-09-16 (EF-8) carries it that`
- 189: `#: ''base_evidence'').  Only ''lookback_hours'' is read; the live value on the retired node-22 host was`
- 203: `#: live pass on the retired node-22 host measured 2026-09-16 carried 76, without exception.  Only`
- 215: `#: pass on the retired node-22 host measured 2026-09-16 carried ''[0, 12]'', the code default.  The`
- 2454: `#     production main path (every live blocked candidate measured on the retired node-22 host)`

`tests/test_production_scheduler.py`

- 12356: `# Incident geometry: the live journal of the retired node-22 host recorded ''forcing_version: null''`
- 14595: `# B12 (round-2 V5-C1) production-scale regression pin: on the retired node-22 host the`
- 14636: `# Inside the production band measured on the retired node-22 host (1.6-2.0 MB), i.e. far above the`
- 18317: `# every production interpreter (CI 3.11, node-27 3.11.15, the retired node-22 host 3.12.7) -- a`
- 22814: `on the retired node-22 host is exactly this: pass status ''submission_failed'', candidate`
- 22890: `Four passes on the retired node-22 host landed as ''resource_limit_blocked'' with the crash site`
- 35920: `# #3061: the retired node-22 host lost NHMS_SCHEDULER_TEMP_ROOT on 2026-10-15 and every pass was`
- 42058: `# shape on the retired node-22 host for the 7 wedged new-basin models: the checkpoint the`
- 42793: `The full-window probe on the retired node-22 host (1280 rows) shows exactly one not-ready reason`
- 42859: `such rows per pass on the retired node-22 host.  Classification now happens first and a`
- 42913: `# on the retired node-22 host have this shape.`
- 42978: `# 392 not-ready rows in the window of the retired node-22 host carry this reason and the 14`
- 43548: `Measured on the retired node-22 host: the manifest carries ''checksum'' / ''ic_file_uri'' /`
- 43714: `The pass ''scheduler_2026082207_dc7374b257be'' on the retired node-22 host decided 30/30 candidates`
- 51384: `"""2.2 — the live incident geometry of the retired node-22 host, end to end.`

`tests/test_publish_registry_calibration_overrides.py`

- 561: `was not needed, and the active HHe packages on the retired node-22 host already ran the delivered`

`tests/test_scheduler_backfill_predecessor.py`

- 1477: `# dead chain observed on the retired node-22 host (four ''M1''' blocks at ''2026080700'', a`

`tests/test_scheduler_held_reservation_block.py`

- 3: `Production shape (the retired node-22 host, 2026-09-27, IFS 0925 12Z): the forecast array submit of`
- 181: `"""The producer's forcing sidecar per member, as on the retired node-22 host (forcing succeeded)."""`

`tests/test_scheduler_journal_scope_census.py`

- 201: `the retired node-22 host had no ''active-reconcile/'' and the receipt must say so.`
- 352: `"""The retired node-22 host had no ''active-reconcile/''; the canonical lookup still reads it."""`
- 600: `On the retired node-22 host the census took minutes over the live tree; an unguarded`
- 638: `the retired node-22 host the run cost minutes), so a typed failure raised AFTER the emit`
- 802: `# 6. Record budget: the live tree of the retired node-22 host needed the override`
- 810: `"""The exact failure the retired node-22 host hit on 2026-09-02 with the default budget.`

`tests/test_scheduler_refresh_deployment_contract.py`

- 663: `# (the retired node-22 host, 2026-10-08: a pass of 126 minutes lost that day's refresh).`

`tests/test_scheduler_refresh_installer_failure_paths.py`

- 544: `"""The July re-install snapshot of the retired node-22 host: rollback leaves the July unit files, disabled."""`

`tests/test_shud_runtime.py`

- 4666: `# Mock that mirrors the REAL compiled SHUD binary observed on the retired node-22 host:`
- 6990: `"""Regression for the real-binary finding on the retired node-22 host.`

`tests/test_slurm_gateway_auth_deployment.py`

- 100: `The Python 3.12.7 environment that was active on the retired node-22 host had a live-proven`

`tests/test_state_index_read_time_fields.py`

- 6: `JSON nodes per entry (the retired node-22 host, 2026-11-11: 252,205 vs 227,897 nodes for 12,154`

`tests/test_state_index_retention.py`

- 1078: `# The largest pass evidence on the retired node-22 host was 4.5 MB of a 5 MB budget with 384 nested`

`tests/test_state_qc.py`

- 632: `"""The exact shape that stalled the #1699 backfill on the retired node-22 host.`
- 703: `"""The exact shape that falsified the 0.2 m ceiling on the retired node-22 host (job 33072_4).`

`tests/test_tile_publisher.py`

- 2170: `# additionally covered on the retired node-22 host).`

## A dated observation inside a live page (56)

`docs/ForcingReplace/CMFD 建模资产向 IFSGFS Direct-Grid 的安全迁移.md`

- 5: `> 当前规模口径（2026-07-18）：node-22 共有 18 个业务流域（12 旧 + 6 新），每个`
- 1157: `- **当时 13 模型历史基线的模型输入权威源 = object-store release-frozen 包**（'/home/ghdc/nwm/object-store/models/basins_<basin>_shud/<release>/package/'，当时 13/13 bas...`

`docs/forcing数据处理流程与rSHUD一致性说明.md`

- 5: `> **当前生产口径（2026-07-18）**：node-22 的 18 个流域均已迁移为 source-scoped`

`docs/runbooks/failed-basin-retry.md`

- 284: `**Status: observed on the production node-22 scheduler.** Fix deployed at '5ed81a36'`
- 334: `not store it** ('AccountingStoreFlags = (null)', Slurm 23.11.4, measured on node-22`
- 731: `| 'legacy_unversioned_read_only' (shape (c)) | every pass | 'escalate' | none: since #2674 no current writer produces the shape (every journal ...`

`docs/runbooks/node22-control-plane-manual-recovery.md`

- 192: `2026-09-15 记录时 node-22 的 pass 文件接近 5 MB 上限，size fallback 现实中会出现（'w3' 上未重测）。`
- 269: `起 node-22 的 'raw → forcing → runs' 停止推进，2026-09-16 实测最近 20 趟共 760 条 blocked`

`docs/runbooks/production-ops/artifacts-and-storage.md`

- 256: `但生产 copyback root 不在本机盘上：node-22 的 '/ghdc/data/nwm/object-store'`
- 272: `跨主机的互斥靠**锁原语**成立（2026-09-14 实测，ADR 0008）：node-22 NFS client 的`
- 274: `'flock' 与 node-22 'flock' **不**互斥。2026-11-23 在 'w3' 上重测，结论相同（同一 receipt）。`
- 302: `（POSIX unlink 语义），前提是这条路径上没有 sticky bit。2026-09-10 node-22`
- 356: `该文件不在版本管理里，所以**不能拿 '.example' 当证据**。2026-09-10 在 node-22`
- 397: `node-22 实测 'stat -c '%F %a %u' "$L"' -> 'regular empty file 600 1103'）：`
- 462: `2026-09-13 在 node-22 上叫 'huser'）——它是唯一一级 producer 与扫描**都不放权**的目录（backfill 新建`
- 519: `'nwm' 与 'frd_muziyao'，2026-09-13 node-22 上是包括 'frd_muziyao' 在内的七个人类账号。授权范围仅限`

`docs/runbooks/production-ops/file-provider-refresh.md`

- 24: `refresh user unit 不启用 'PrivateTmp'：node-22 的 user-systemd mount namespace 会在该模式下`
- 672: `不读、也不写任何跨调用的文件。node-22 上遗留的 31 字节 'scheduler.before'（2026-09-25 记录，#2294）被忽略，原样留着即可。`
- 673: `- **node-22 现状**（2026-09-25 记录，#2294）：'install-state/' 里的基线写于 2026-07-15（'refresh.before' =`
- 898: `node-22 旧状态（2026-09-25 记录，#2294）没有这个标记：探针 timer 是 armed 的，所以 '--install' 会先要求 '--rollback'；那次`

`docs/runbooks/production-ops/gateway-and-services.md`

- 15: `> | node-22 '/volume/nwm/Basins' | 本地 175 T xfs ('/dev/sda') | **投递落点与权威**：'NHMS_BASINS_ROOT'，scheduler / baseline publish / provision 全走它 |`
- 16: `> | node-22 '/ghdc/data/nwm/Basins' ≡ node-27 '/home/ghdc/nwm/Basins' | NFS 'ghdc:/home/ghdc'（同 inode，确为一份） | node-27 ingest 的 'BASINS_ROOT'；#16...`
- 523: `- 'python -m services.slurm_gateway' 在 node-22 运行。`
- 524: `- node-22 diagnostic API '/health' 在 ':8001' 返回 '{"status":"ok",...}'（该单元`
- 526: `- node-22 '/ghdc/data/nwm/object-store' 与 '/ghdc/data/nwm/published'`

`docs/runbooks/production-ops/known-issues-pipeline.md`

- 215: `check (procps-ng on node-22, as recorded for #3113 on 2026-11-10, excludes`

`docs/runbooks/production-ops/known-issues-state-index.md`

- 367: `'include_direct=False'，所以 direct 文件**一次都不计**。node-22 在 2026-09-02`
- 380: `node-22 detached worktree + '/scratch/frd_muziyao/NWM/.venv/bin/python -m'）：`
- 398: `node-22 活树的 'include_direct=False' 原始计费是 **148,381**（'latest/**' 7,898 个`
- 415: `- 结论：node-22 当前**没有**分叉行，规划中的 guarded repair 命令`
- 418: `时跑的（node-22 上这个 oneshot 跑得久）。**只读 census 与调度器同时跑是被接受`
- 479: `fail-closed。2026-09-25 的 node-22 private index 是 9,950 条 / 203,581 个 JSON 节点 /`
- 485: `'state_snapshot_index' 块**不带**（它们整块进 scheduler pass evidence，#2548 于 2026-09-26 记录的 node-22 最大`
- 506: `'<uri>' 按调用点填确切字符串（2026-11-11 读 node-22 'compute.scheduler-dbfree.env'：`

`docs/runbooks/production-ops/operating-scope.md`

- 17: `- node-22 Slurm Gateway process is active; node-22 diagnostic API '/health' on`
- 31: `- node-22 scheduler registry：两份 'scheduler/registry/manifest-last.json'`
- 353: `| 1 注册表 | NFS 'manifest-last.json' 已移除，备份见上（与 manifest 同目录）。node-22 本地副本 '/scratch/frd_muziyao/nhms-prod'：核查结果见 2026-09-29 receipt |`
- 387: `| 1 注册表 | NFS manifest 已移除 4 项，备份见上。node-22 本地副本 '/scratch/frd_muziyao/nhms-prod'：核查结果见 2026-09-29 receipt |`

`docs/runbooks/production-ops/recalibration-and-archive.md`

- 685: `[2026-09-08 node-22 journal-retention live activation](../receipts/2026-09-08-node22-journal-retention-live-activation.md)`

`docs/runbooks/production-ops/service-bringup.md`

- 325 (shorthand): `2026-06-30 现场 22 节点的 Basins 根为 '/volume/nwm/Basins'（Linux 路径区分大小写；`
- 499: `2026-08-22 在 node-22 上，flash '/scratch' 不支持保留权限位，'cp -a' 每个文件都报`
- 696: `约 20 分钟，node-22 48 核，注意别顶满；计算控制主机 'w3' 是 40 核，2026-11-24 采集，见 'w2-w3-compute-topology.md' §3）。注意 forcing 路径的 source 段是`
- 824: `**2026-08-22 authority（node-22 实测 canonical manifest，历史快照）**：共 24 个业务流域，`

`docs/runbooks/production-ops/stuck-detection.md`

- 697: `本 session（#2570，2026-09-23 记录）在 node-22 实测 reconcile 'match_count 2' 无法自行收敛。tracker 里这两条的`

`docs/runbooks/scheduler-dbfree-typed-reasons.md`

- 621: `3. **旧冻结 index**：#2042 之前写入的 forecast_index（如 2026-09-14 记录时 node-22 上`
- 864: `scheduler owner，绝不手改 journal（2026-09-28 node-22 生产 journal 中此类行为 0）。`

`docs/runbooks/tier-node27-timeseries-storage.md`

- 4628: `while that window was still inside the product-regeneration horizon; node-22`

`docs/spec/03_database_design.md`

- 309: `> 而真正在 node-22 上跑的 'dg_*' 行 **0 true / 153 false**。`

`infra/env/README.md`

- 162: `it has no tracked template. Verified on node-22 read-only 2026-09-02, receipt`
- 202: `(exists on the node-22 login host and on compute node cn01, 2026-09-02),`
- 205: `- '/ghdc/data/nwm/Basins' also exists on the node-22 **login host**`
- 240: `contents. Read on node-22 2026-09-10 ('-rw-------' 'frd_muziyao:huser'):`
- 279: `'/ghdc/data/nwm/object-store' on node-22 is an NFSv4.2 mount of`
- 339: `node-22: '/ghdc' 755 root:root, '/ghdc/data' 777 root:root,`
- 597: `At classification time the live node-22 'compute.scheduler-dbfree.env' lacked`

`infra/env/compute.scheduler-dbfree.env.example`

- 98: `# node-22 live env (read-only, 2026-08-17); the two local roots below must stay`

## A page whose opening declares the whole document not current (10)

`docs/runbooks/forcing-copyback-backfill.md`

- 14: `适用范围：历史记录。pre-#837 时该流程由计算角色（当时在原 node-22 主机上）补拷历史已发布 q_down`
- 29: `历史 pre-#837 命令曾在原 node-22 主机的 checkout root 执行并加载 'infra/env/compute.host.env'：`
- 78: `但生产 copyback root 是 NFS（2026-09-10 在原 node-22 主机上实测 '/ghdc/data/nwm/object-store' 是`
- 93: `2026-09-10 在原 node-22 主机上实测：'/ghdc' 755 root:root、'/ghdc/data' 777 root:root、`
- 115: `（2026-09-14 在原 node-22 主机与 node-27 之间实测，ADR 0008；'w3' / 'w2' 作为 client 未重测）。`

`docs/runbooks/two-node-deployment-overview.md`

- 12: `> - **node-22 是纯计算 / Slurm / SHUD / artifact producer**，不连任何活 DB`
- 17: `> - node-27 是 live DB/display/frontend oracle；node-22 只在改 sbatch、Slurm`
- 131: `这条边界最初来自原 node-22 主机所在集群的 live probe（本文 2026-06-22 更新时的记录）：那里的计算节点未必直接挂载 '/ghdc'。`
- 323: `下面两条 'jq' 在计算控制主机上以生产用户执行（主机与角色见 ['w2-w3-compute-topology.md'](w2-w3-compute-topology.md#1-主机与角色) §1）。原 node-22 主机上的 journal 副本停在 2026-11-23T02:34Z...`
- 407: `- 计算节点的 GRIB 工具链（'cdo' + 'libeccodes'）：计算节点（原 node-22 主机所在集群 cn01-24 上的记录，'w3' / 'w2' 上未重读）系统通常不带 'cdo'`

## A scenario title (a key of the spec tooling) (9)

`openspec/specs/basin-retirement/spec.md`

- 27: `#### Scenario: The node-22 removal has not finished`

`openspec/specs/node22-db-retirement-cutover/spec.md`

- 66: `#### Scenario: Active env templates reject node-22 DB`

`openspec/specs/node27-download-orchestration/spec.md`

- 47: `#### Scenario: NFS raw manifest handoff is complete before node-22 scheduling`

`openspec/specs/production-scheduler-orchestration/spec.md`

- 30: `#### Scenario: bounded node-22 live pass`
- 38: `#### Scenario: concurrent node-22 business pass`

`openspec/specs/production-topology-contract/spec.md`

- 37: `#### Scenario: Active node-22 DB writer assumptions are flagged`
- 157: `#### Scenario: Raw-ready cycle skips node-22 download`
- 210: `#### Scenario: Guardrails block node-22 DB drift`
- 282: `#### Scenario: Node-22 local PostgreSQL is marked do-not-connect`

## A requirement title about the retired host or its database (4)

`openspec/specs/forcing-domain-handoff/spec.md`

- 101: `### Requirement: Archived/stopped compatibility-only node-22 rollback mirror is explicit-DSN, allow-flagged, and sunset/removal-bound`

`openspec/specs/node22-db-retirement-cutover/spec.md`

- 8: `### Requirement: Node-22 historical PostgreSQL is stopped only after DB-free proof`
- 60: `### Requirement: Guardrails prevent reintroducing active node-22 DB assumptions`

`openspec/specs/production-topology-contract/spec.md`

- 183: `### Requirement: Historical node-22 PostgreSQL retirement remains separately gated`

## Left by the umbrella's Non-Goals (1)

`docs/governance/GOVERNANCE_8_FINAL_EVIDENCE_MAP.md`

- 117: `- No production topology change and no node-22/node-27 role migration.`

