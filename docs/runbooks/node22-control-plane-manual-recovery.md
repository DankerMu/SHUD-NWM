# Control-Plane Manual Recovery Runbook of the Compute Role

本文的命令都在**计算控制主机**上以生产用户执行；主机与角色、怎么进入见
[`w2-w3-compute-topology.md`](w2-w3-compute-topology.md#1-主机与角色) §1。
计算角色自 2026-11-23 起由 `w3`（计算控制主机）和 `w2` 承载；原 node-22 主机 `210.77.77.22` 已退出 NWM 计算，仅作 rollback archive，
本文的任何命令都**不得**在那台主机上执行。`node22` 是计算角色的代号，留在本文的文件名、slug、脚本名和 unit 目录名里。

> **回滚提示**：原 node-22 主机上的 scheduler journal 副本停在 2026-11-23T02:34Z。回滚到那台主机不是"把定时器
> 开回来"——必须先停 `w3` 的 scheduler 定时器，再把 `w3` 的 journal（或 NFS 上
> `operator-archives/w3-scheduler-journal/` 的备份）拷回去；步骤见
> [`w2-w3-compute-topology.md`](w2-w3-compute-topology.md) 第 9 节，且需要新的运维决定。

display API 在 `display_readonly` 模式下对控制面动作返回 409；`POST /api/v1/runs/{run_id}/retry`
自 #3157 起在**所有**服务角色上都返回 409 `CONTROL_PLANE_MANUAL_ACTION_REQUIRED`。两者 payload 的
`recovery_runbook` 都指向本文（slug `node22-control-plane-manual-recovery`，
`apps/api/routes/pipeline.py`）。DB-free scheduler 在七类终态决策上写
`retry_policy.manual_retry_required: true`，本文给出"怎么找到它们"和"每一类走哪个
入口"。

## 执行纪律（计算控制主机）

- 活动 checkout 的 `.venv`（Python 3.11.x）经 NFS 被 w3、w2 上的 Slurm 作业和 scheduler 定时器
  共用：**禁止** `uv sync` 与裸 `uv run`，系统 Python 也不是替代；原 node-22 主机上按 #1831 保留的
  3.12.7 环境已不是活动环境，那里**不要**运行任何 `uv` 命令。环境只在部署改了 `uv.lock` 时同步，且须
  scheduler 定时器已停、没有在跑的 pass、Slurm 队列里没有 NWM 作业。一律在 w3 上用活动解释器 + `-m`：

  ```bash
  cd /scratch/frd_muziyao/NWM
  /scratch/frd_muziyao/NWM/.venv/bin/python -m services.orchestrator.cli <subcommand> ...
  ```

- 验证未合入的分支时不要 `git pull` 共享 checkout：`git worktree add --detach` 到
  `/scratch/frd_muziyao/tmp/<wt>`，**先 `cd <wt>`** 再
  `PYTHONPATH=<wt> /scratch/frd_muziyao/NWM/.venv/bin/python -m ...`，并确认
  `services.orchestrator.__file__` 位于 worktree 内；用完 `git worktree remove`。
- 本文所有命令都不连 DB。写 journal 的命令默认 dry run，只有显式 `--attest` /
  `--execute` 才写。

## 第一步：列出等待 operator 的候选（`list-operator-actions`）

`list-operator-actions`（#1186）是只读列举面：不连 DB、不读 journal（决策只在 evidence 里）、
不写任何字节。它扫 evidence root 顶层按 mtime 最新的 `--passes` 份终态 pass 文件
（`scheduler_*.json`；`*.pre_execution.json` 不是终态 pass，不计），**按 decision 字面**列出第二步那张表里
**七类**等待 operator 的候选（不看 `manual_retry_required` 布尔，所以 bounded 摘要 pass 里的条目照样
列出），并额外列出 breaker 释放了执行槽的 backfill cycle 的每个模型——这类 cycle 不构造候选，
只出现在 not-selected `source_cycles` 里。

- **evidence root 取值**（#2399）：**不要**引用登录 shell 里的 `$NHMS_SCHEDULER_EVIDENCE_ROOT`——
  交互 shell 不加载 unit 的 EnvironmentFile，那个变量多半**根本没设**（空串 → `--evidence-root ""`
  → 命令回落到同名环境变量 → 仍是空 → exit 2），更糟的情况是它被谁 export 成了别的路径，于是
  命令在**错的目录**上干净地返回 `exit 0`——"没有待办"其实是"这里一份 pass 都没有"。
  权威是 systemd unit `nhms-compute-scheduler.service` 实际加载的那份 env 文件；原 node-22 主机的 checkout
  里还有一份 `infra/env/compute.env`，是另一份、已漂移的文件（`w3` 的生产 checkout 里没有它，2026-11-27 读，见
  [receipt](receipts/2026-11-27-w3-env-dir-and-copyback-root.md)），在哪里看到它都**不要**用它。下面第一条命令把 root 从该文件里
  显式取出来（`sed`，不 source，避免把整份 env 灌进当前 shell）：

```bash
cd /scratch/frd_muziyao/NWM
# 0) unit 到底加载了哪些 env 文件（核对下一行写死的路径就是其中之一）
systemctl --user show nhms-compute-scheduler.service -p EnvironmentFiles
# 1) 从那份文件里取 root（最后一次赋值生效，与 systemd 一致）
EVIDENCE_ROOT="$(sed -n 's/^NHMS_SCHEDULER_EVIDENCE_ROOT=//p' \
  /scratch/frd_muziyao/NWM/infra/env/compute.scheduler-dbfree.env | tail -n 1)"
echo "evidence_root=${EVIDENCE_ROOT:?未取到 root：核对上一条命令列出的 EnvironmentFiles}"
# 2) 只有拿到非空 root 才跑列举
/scratch/frd_muziyao/NWM/.venv/bin/python -m services.orchestrator.cli \
  list-operator-actions \
  --evidence-root "$EVIDENCE_ROOT" \
  --passes 6
echo "exit=$?"
```

- **receipt 必须自证跑对了地方**（#2399，两条都要看，缺一条结论作废）：
  - `evidence_root` 字段 == 上面第 1 步取到的 `$EVIDENCE_ROOT`（命令把**实际扫描的** root 回显在
    receipt 里，正是为了让这条核对不依赖记忆）；
  - `passes_scanned > 0`。`passes_scanned: 0` 表示该 root 下一份终态 pass 文件都没有——这时的
    `exit 3` 是"无从判定"，而**不能**读成"没有待办"；先回到第 0 步核对 root，再看 scheduler
    timer 是否在跑。

`--evidence-root` 省略时才回落到 `$NHMS_SCHEDULER_EVIDENCE_ROOT`（上面按口径显式传，不走这条）；
`--passes` 默认 6，必须是 ≥ 1 的整数
（否则 exit 2，与 root 取错同码）。输出是一行 sorted-key JSON receipt，退出码带语义：

| exit | 含义 | 处置 |
|---|---|---|
| `1` | 列出了至少一条待办（`operator_actions` 非空） | 按第二步逐条处置 |
| `0` | 扫过的窗口里**没有在册的七类待办，且窗口本身可信** | 不用动手；但它不是健康检查，见下 |
| `3` | **无法判定**——命令本身跑成功了，只是这批 pass（或一份掉队的 pre-execution 预留）不足以下结论 | 读 receipt 定位原因（`non_evaluating_passes` / `unreadable_passes` / `candidate_lists_dropped_passes` / `orphan_reservations`），等下一趟范围完整的 pass 再跑；**不得**当成 `0` |
| `2` | **root 级**用法错误：evidence root 缺失/不可读（多半是 root 取错），或 `--passes` 不是 ≥ 1 的整数 | 核对上面的 root 口径与 `--passes` 后重跑 |

**`2` 只表示 root 级失败。** 单个 pass 文件读不了——半写、超 5 MB、扫描过程中被 retention
删掉——都**不是** `2`：它们计入 `unreadable_passes`，扫描继续，其余 pass 照常列出，结果最差是 `3`。
所以看到 `2` 就去查 root 与 `--passes`，不要去查单个文件。

receipt 字段：`evidence_root`（**实际扫描的** root，按上面那条自证）、`passes_scanned`（实际扫到的
终态 pass 份数，按上面那条自证 > 0）、`operator_actions` / `operator_action_count`（每条带
`candidate_id`、`source_id`、
`cycle_time`、`model_id`、`decision`、`reason`、`attempt`、`retry_limit`、`occurrences`、
`recorded_init_state_id`、`first_seen_pass` / `last_seen_pass` / `seen_in_passes`）、
`unreadable_passes`、`candidate_lists_dropped_passes`、`non_evaluating_passes`（每条带
`pass` / `status` / `reason`）、`orphan_reservations`（#2405，每条带 `reservation` / `pass_id` /
`reserved_at` / `reason`，见下面 `3` 的最后一条）、`restart_reconcile_unscanned_passes`（#2668，每条带
`pass` / `reason`：`restart_reconcile_absent` / `restart_reconcile_skipped` / `reserved_unbound_error` /
`reserved_unbound_outcomes_absent`）。

- **held reservation（#2668）**：restart reconcile 解不开的 held forecast master 不在 `blocked_candidates` 里（#2667 把
  成员判成 `skip` / `active_duplicate_pipeline`），本命令从各趟 `restart_reconcile.reserved_unbound.outcomes[]` 把它列成
  decision `held_reservation_unresolved`。这类条目的字段不同：`job_id`、`source_id`、`cycle_time`、`reason`（reconcile
  action）、`submission_attempt_started_at`、`operator_command`（`bind-reserved-job` / `triage` / `escalate`）、
  `recovery_runbook`、`first_seen_pass` / `last_seen_pass` / `seen_in_passes`，无出口时另带 `follow_up_issue`。它和其他
  待办一样让命令 exit `1`；下一趟跑过 reconcile 的 pass 不再报该 job 时条目消失。只有 reconcile 车道真正跑过的 pass
  才提供这类条目，其余 pass 记进 `restart_reconcile_unscanned_passes`、不改退出码——这是 exit `0` 的第五条已知边界：
  它不为只出现在这些 pass 里的 held 行背书（held 行会持续存在，下一趟跑过 reconcile 的 pass 会列出）。

- **合并了多趟的条目，值来自哪一趟**：同一候选在窗口里出现多趟时只列一条，除
  `first_seen_pass` / `seen_in_passes` 外**所有值字段都取 `last_seen_pass` 那一趟**（`candidate_id`
  在最新趟没有时——breaker 释放腿本来就没有——回退到已知值）。这条对
  `recorded_init_state_id` 尤其重要：拿它去 `confirm-operator-reentry` 的 pin 必须是**当前**
  token，陈旧 token 会在 dry run 之前就被拒。

- **`3` 是"无法判定"，不是"出错"**。命令正常跑完并打了 receipt，只是窗口里没有一趟
  「候选构造跑过、证据完整、范围完整」的 pass 可以为"没有待办"背书。成因看
  `non_evaluating_passes[].reason`：
  - `status_not_evaluating`——终态 status 不在候选构造之后写的闭合白名单里（`lock_contended`、
    `preflight_blocked`、`lease_lost`、异常路径的 `resource_limit_blocked`，以及任何未来新增的
    未知 status 一律落在这一侧）。**凡是不在该白名单里的 status，一律按不可判定处理并升级上报，
    不是只向前等**：白名单是闭合集合，将来新增的候选构造后终态 status 若不在表里且成为常态，
    本面会**持续** `3`，向前等永远等不到；口径与下面 `scope_unknown` 一致。该白名单与写入方的机械
    对账见 `tests/test_operator_action_status_closure.py`（#2442：从 writer 源码反算 status 字面量；
    注意它盖不住"已有 status 的落盘时机挪到候选构造之前"这半边——那半边表现为**静默的 `exit 0`**，
    不是 `3`）；
  - `size_fallback_source_cycles_summarized`（#2402）——超 5 MB 预算的 size fallback 产物，但写入器
    **保留了** breaker 释放条目的一份**有上限的**投影（`limit.source_cycles` 为
    `{status: summarized, breaker_released_total, retained}`）：这些释放的模型**照常列在
    `operator_actions` 里**（有待办即 `exit 1`），所以这条 reason 不等于"什么都看不见"。它仍然算
    非可求值：投影之外的 source cycle 全丢了，且投影本身可能溢出——`retained <
    breaker_released_total` 就是溢出的现场证据。处置：**先按列出的待办办**；没有待办时按
    `3` 向前等；
  - `size_fallback_source_cycles_absent`——同样是 size fallback 产物，但 `limit.source_cycles`
    标记为 `dropped` **或整个不在**（后者是 #2402 之前的写入器写的旧文件，一律按 `dropped` 读，
    绝不读成"没有释放"）：这趟 pass 一条 breaker 释放都留不下，因此看不见（它自己摘要里的 blocked
    候选仍会被列出）；
  - `scope_narrowed`——这趟 pass 的范围被收窄了，见下一条；
  - `scope_unknown`——status 可求值，但 pass 文件里下面这些字段**有任一不在**，范围无从判断，
    按"可能只看了一部分"处理：
    - `backfill.enabled`；
    - `operator_filters` 的 `basin_ids` / `model_ids` / `expression`；
    - 顶层 `sources`；
    - `cycle_window.lookback_hours`；
    - `counts.selected_model_count`；
    - `runtime_config.allowed_cycle_hours_utc`。

    整个 `backfill` / `operator_filters` / `sources` / `cycle_window` / `counts` / `runtime_config`
    键缺失、键在而字段残缺、`sources` 不是字符串列表、`lookback_hours` 或 `selected_model_count`
    不是整数（`true` 也**不算**整数）、`allowed_cycle_hours_utc` 不是整数序列，**都算**。
    分界线：**字段在、值收窄 → `scope_narrowed`**（运维自己下的指令）；**字段不在 →
    `scope_unknown`**（读不到，缺的字段不会被当成空默认值）。
    这些字段是写入器**无条件**写出的（`services/orchestrator/scheduler_evidence.py::base_evidence`
    里 `operator_filters` 是四键 dict 字面量，同一函数写 `sources: list(config.sources)`、五键
    `cycle_window` 和 `runtime_config` 且此后从不被覆盖；
    `services/orchestrator/scheduler_runtime.py::run_once` 里写 `counts` 的 dict 字面量，以及
    `if self.config.backfill_enabled:` 的 if/else
    两条腿都写 `backfill` 且都带 `enabled`），所以线上真出现 `scope_unknown`，说明这份 pass 文件
    被截断或被外部改过——**属于要查的异常，不是正常状态**，按异常上报而不是只等下一趟。
  - `no_models_evaluated`——`counts.selected_model_count == 0`：这趟 pass **一个模型都没求值**，
    既不是范围收窄（没有任何运维指令），也不是读不到（值是明确的零）。可达且不需要任何运维操作：
    db-free 注册表清单允许 `models: []`（`services/orchestrator/scheduler_file_providers.py::_validate_registry_manifest`
    只校验 schema/新鲜度/校验和/上限，**没有下限**），清单非空但被
    `services/orchestrator/scheduler_models.py:141-149` 全部排除（inactive / not_runnable /
    not_shud_model / 元数据不全 / 重复身份）同样落到零模型，而 registry 仍是 `ready`。
    这类 pass 的证据里 `backfill.enabled` **仍是 `true`**（写侧记的是**配置**的腿，不是实际走的腿），
    所以只有这个计数说实话。处置：**查注册表清单**（它为什么筛空了），与 `scope_unknown` 同档上报，
    不要只等下一趟。线上历史：2026-09-16 实测每一趟 `selected_model_count` 恒为 76，无一例外，从未为零。

  另外 `candidate_lists_dropped_passes` 非空（`limit.candidate_lists == "dropped"`）也是 `3`：
  丢了候选列表的 pass 既不能列出待办，也不能证明没有待办；`unreadable_passes` 同理。
  **`orphan_reservations` 非空同样是 `3`**（#2405，且与 pass 的 reason 表并列，不在
  `non_evaluating_passes` 里）：某趟 pass 写下了 `<pass_id>.pre_execution.json` 预留，却
  **从来没写出终态 `<pass_id>.json`**，而它的 `reserved_at` 比"最新那趟可求值且范围完整的 pass"的
  `started_at` 还新——也就是说，回答"没有待办"的那趟 pass 比它旧，管不了它提交出去的东西。
  判活看预留文件的 mtime：pass 活着时它的 lease 心跳会一直刷新该 mtime，所以
  `reason` 只有两种——`lease_stale`（mtime 老过该预留自己 `lease.ttl_seconds` 的 **2 倍**）与
  `lease_absent`（预留里根本没有 `lease` 块，#2405 之前的写入器，新鲜度无从证明，按 fail-safe 报）。
  **`lease_absent` 在 #2405 的滚动部署窗口里有一个无需修复的成因**：新码部署时，一趟由**旧码**起的
  pass 可能还在飞，它的预留天生没有 `lease` 块，因此**活着也会**读成 `lease_absent`——这一条不要按下面
  的处置去修，等下一趟由新码写完的 pass 再跑本命令即可；把部署赶在下一次 timer tick 之前，这种一过性
  `exit 3` 窗口最多出现一次。
  由**新码**写下预留的在飞 pass 其 mtime 是新的，**不会**被报，`exit 0` 的日常不受影响。处置（`lease_stale`，
  以及部署窗口之外的 `lease_absent`）：确认该 pass_id 的
  进程/作业确实已经死了（`systemctl --user status nhms-compute-scheduler.service`、看那趟的日志），
  再按第二步处置它可能留下的半截状态；有待办时 `exit 1` 优先，孤儿预留不会盖掉待办。
  2026-09-15 记录时 node-22 的 pass 文件接近 5 MB 上限，size fallback 现实中会出现（`w3` 上未重测）。
  `unreadable_passes` 里还会出现**扫描期被删掉**的文件（retention timer
  `nhms-scheduler-evidence-retention.timer` 与本命令并发时的正常现象）：这类文件连 mtime 都没读到，
  在时间序里定不了位，因此按**全局否决**处理——不论它落在哪个位置，本趟结果都是 `3`。隔一会儿重跑
  即可，不必去查 root。
  **除上面明确要求升级上报的三条**（不在白名单里的未知 status、`scope_unknown`、
  `no_models_evaluated`）外，其余成因的处置是
  **向前等**：隔一会儿重跑本命令，让窗口里出现新的范围完整 pass，**不要**自己去翻更旧的
  pass 判"没有待办"——断路器可能在那趟旧 pass 写完之后才释放了某个 cycle。
- **窄范围 pass 不构成"没有待办"的证据**。`plan-production` 带 `--disable-backfill`、
  `--model-id` / `--basin-id`、`--source`、`--lookback-hours 0`，或把允许的 cycle 小时收得比生产
  默认还窄（pass 文件里分别落成 `backfill.enabled=false`，`operator_filters` 的 `model_ids` /
  `basin_ids` 非空或 `expression` 非 null，顶层 `sources` **没覆盖**全集 `gfs` + `IFS`，
  `cycle_window.lookback_hours <= 0`，以及 `runtime_config.allowed_cycle_hours_utc` **没覆盖**
  代码默认 `(0, 12)`）跑出来的 pass，没列出待办只说明**这个子集里**没有；尤其 breaker 释放的条目
  **只在 backfill 腿产生**，一趟关掉 backfill 的 pass 结构性看不见它；同理零宽时间窗（`lookback 0`，
  `--cycle-time` 也会把它设成 0）对**所有更旧的 cycle 全盲**，而 breaker 释放按构造坐在最旧那侧
  （`services/orchestrator/scheduler_discovery.py::_select_backfill_source_cycles` 的 §8.7 quarantine breaker 循环）；cycle 小时集合则直接在
  `discover_cycles` 里把不在集合内的 cycle 过滤掉。`--source` 与 cycle 小时判的都是**覆盖**不是
  相等：`--source gfs --source IFS --source ERA5` 确实把 gfs/IFS 都看过了，算范围完整；
  `allowed_cycle_hours_utc = [0, 6, 12, 18]` 同理把默认的 0/12 都看过了。只有子集才算收窄。
  **cycle 小时的完整性权威是代码默认值，不是 0-23 全天**：生产就跑默认 `[0, 12]`，按全天判会把
  每一趟生产 pass 打成收窄，制造假 `3`。
  命令把这类 pass 以 `scope_narrowed` 计入 `non_evaluating_passes`（它自己范围内的待办照样列出），
  既不清除也不拉响更早那趟隐藏 pass 的警报。**整窗口都是窄范围 pass 时结果是 `3`，不是 `0`**。
- **`0` 的四条已知边界（已裁决，不是缺陷，但读 `0` 时必须知道）**：
  1. **时间窗**：`0` 断言的是「这趟 pass 在**它自己的**时间窗
     `[cycle_window.start_time_utc, cycle_window.end_time_utc]` 内没有待办」。窗口止于 pass 时刻往前
     `cycle_lag_hours`、再往前跨 `lookback_hours`；生产值以 `infra/env/compute.scheduler-dbfree.env.example`
     为准（#3225 起 lookback 32 h、lag 10 h），即比 lag 更新的 cycle 不落在任何窗口里。某个来源设了
     自己的 lag 时（evidence 有 `cycle_window.cycle_lag_hours_by_source`，#3519），该来源实际看到
     `end_time_utc` 之后、直到它自己那条边的 cycle；记录的窗口仍按共享 lag，只会少报、不会多报。仓内
     不存在可比的「完整时间窗」权威（生产值与代码默认 lookback 24 并不一致），所以窗口宽度本身不判
     收窄，只有零宽那个退化值判。
  2. **单槽**：backfill 腿每源每趟只求值**最旧的一个**未完成 cycle
     （`scheduler_discovery.py:836`），更新的 gap 记为
     `backfill_deferred_waiting_for_prior_cycle`。**不要读得比实际悲观**：`remaining_gaps` 是
     老→新排序（`:733`），被推迟的是**更新的** gap；一条没解决的待办会让它自己那个 cycle 一直是
     gap、继续占着槽，于是——**只要那个 cycle 仍落在后续各趟的发现范围内**（见第 4 条）——它每趟
     都被重新求值、重新列出。真正被推迟的是「更新 cycle 上的待办」，
     而它们在旧 cycle 清空之前也无法被创建。
     **`blocked_journal_predecessor_identity_quarantine` 不受此限**：断路器释放在 `:824-832`
     完成、逐条证据在 `:844-853` 写出，**都在 `:836` 的单槽切分之前**，且释放的是「从最旧起连续
     的全部」，所以这条决策的可见性是完整的。
     这条边界**与 `max_cycles_per_source` 无关**——那个参数对任何 `backfill.enabled=true` 的
     pass 完全 inert（截断在 `:904-906` 的 `_select_legacy_source_cycles` 里，只在不走 backfill
     腿时执行，见 `:700`）。
  3. **inactive 模型**：`0` 对注册表清单里标为 inactive 的模型**不作任何断言**。
     `model_discovery.registry.model_count` 数的是清单里**登记的总数**（含 inactive，取自
     `services/orchestrator/scheduler_file_providers.py:936` 的 `len(rows)`），而
     `model_discovery.active_model_count` 数的是 `list_models(active=True, …)` 的返回，**那道过滤
     发生在 `discover_models` 拿到行之前**（`:152-157`）。因此这段落差 `model_discovery.exclusions`
     **结构上记录不到**——`exclusions` 只能解释「已经进了 rows 之后」被丢弃的模型。
     **为什么不判**：要求两数相等等于规定清单里不许留退役模型，清单退役一个模型就会把生产**永久**
     翻成 `3`；仓内不存在「清单该含多少模型」的权威，与本 change 拒绝为时间窗发明阈值同理。
     查法：直接比 `registry.model_count` 与 `active_model_count` 的差值，别去 `exclusions` 里找。
     2026-09-16 实测每一趟 `model_count = active = runnable = selected = 76`、`exclusions = []`，
     无一例外落差为零——这条边界当时在生产上是空的，但它结构上存在。
  4. **发现面收回（discovery retraction）**：`0` 对「更早、更宽的配置能看见而当前配置看不见的
     cycle 上的待办」**不作任何断言**。第 2 条的缓解之所以带「只要 cycle 仍在发现范围内」这个限定，
     就是因为它依赖**重新发现**，而重新发现跨配置变更不成立：小时过滤
     （`scheduler_discovery.py:728` 的 `_filter_allowed_cycle_hours`）跑在 `:744` 的单槽
     `_select_backfill_source_cycles` **之前**，而候选只从本趟已发现的 cycle 构造
     （`scheduler_candidates.py:257` 的 `for cycle in cycles:`）。于是一个 cycle 的小时离开
     `allowed_cycle_hours_utc`（或 `lookback_hours` 调小把它移出窗口）之后，它不是被「推迟」，而是
     **不再被发现 → 不再产生候选 → 它已经列出过的未决待办从 `blocked_candidates` 与
     `source_cycles` 里同时消失**。
     **为什么不判**：读侧只看得到当前这趟 pass 自己的配置，仓内不存在「上一次配置是什么」的权威，
     与第 1、3 条拒绝发明阈值同理。`allowed_cycle_hours_utc` 是**环境变量专有**旋钮
     （`cli.py` 无对应 flag），要走到这一步需要刻意地把服务环境放宽再收回，不是普通一跑。
     这条边界**与 `max_cycles_per_source` 无关**（理由同第 2 条：它对 `backfill.enabled=true` 的
     pass 完全 inert）。
     **与第 2 条不同，这一条对 `blocked_journal_predecessor_identity_quarantine` 没有豁免**：
     断路器释放走的是 `_select_backfill_source_cycles` 里**已经过小时过滤**的 `discoveries`
     （`:728` 在 `:744` 之前），所以被收回的 cycle 对它同样不可见。
     查法：怀疑收回过就把 `runtime_config.allowed_cycle_hours_utc` 与 `cycle_window.lookback_hours`
     在窗口内各趟之间比一遍，变过就别把 `0` 读成「全都没待办」。
- **`0` 的含义是"没有在册的七类待办"，不是"调度器健康"**。本面只认第二步表里那七个 decision 字面；别的
  error_code 再多、再红，它也不会出现在 `operator_actions` 里。实例（#2432）：2026-09-15 13:45 CST
  起 node-22 的 `raw → forcing → runs` 停止推进，2026-09-16 实测最近 20 趟共 760 条 blocked
  candidate 全部是 `error_code=FORCING_VERSION_ROW_ABSENT` 且 `manual_retry_required=False`——
  这批候选不在那几类之列，于是本命令在管线已经死了一天多的情况下**照契约返回 `exit 0`**。
  **不要拿它当健康检查**，管线是否推进看各自的监控面。
- **窗口之外看不见**：只扫最近 `--passes` 趟，这是定义不是缺陷；`3` 的存在就是为了不把"窗口内
  没看见"说成"没有"。需要更宽的窗口就加大 `--passes`（无上限；2026-09-16 记录时每份 pass 文件接近 5 MB，`w3` 上未重测，按需加）。
- **摘要 pass 的 `null` 字段怎么读**。bounded 摘要（`limit.candidate_lists=summarized`）丢了
  `state_evidence`，但保留 `decision`、`recorded_init_state_id`，以及 `retry_attempt` /
  `retry_limit` / `retry_occurrences` / `manual_retry_required` 里**产出臂实际写过的那几个**
  （保留判据是 `value is not None`，所以 `0` 和 `false` 也留得住）。这几个键不是每臂都有：
  - 预算臂（`blocked_strict_warm_start_init_state_mismatch`）写 `attempt` / `retry_limit` /
    `manual_retry_required`，**从不写** `occurrences`；
  - 断路器臂（`blocked_journal_predecessor_identity_quarantine`）写 `occurrences` /
    `manual_retry_required`，**从不写** `attempt` / `retry_limit`；
  - sink 拒绝臂（`blocked_operator_reentry_restart_stage_refused`）的 `retry_policy` 是
    `{"automatic_retry_allowed": false, "manual_retry_required": true, **_OPERATOR_REENTRY_POLICY}`
    （`services/orchestrator/scheduler_candidates.py::_refuse_confirmed_candidates_off_forecast`），而 `_OPERATOR_REENTRY_POLICY`
    （同文件模块级常量）**只有两个字符串键、不含任何数字键**，所以 `attempt` / `retry_limit` /
    `occurrences` **三个全是 `null`**。这一臂本来也不走 `confirm-operator-reentry`（见第二步的表）。

  receipt 把缺的那些渲染成 `null`。这里的 `null` 意思是**这一臂从来没写过这些字段**，不是
  「scheduler 把数字弄丢了」——不要据此判断摘要有损、更不要据此去翻非摘要 pass 找那个数。
  `recorded_init_state_id` 曾经是个例外（摘要没投影它，读侧也只从 `state_evidence` 单读，于是
  最新一趟一旦是 size fallback 就报 `null`）；#1186 round 2 起写侧保留、读侧行级双读，摘要 pass
  上**也会给出真值**。
  breaker 释放的 backfill cycle 不构造候选，它列出来的条目没有 `candidate_id`（为 `null`），
  同理不是丢了数据。

## 第二步：按 decision 处置

| decision | 入口 |
|---|---|
| `permanent_failure` | `scripts/node22_manual_retry_failed_runs.py`（manual-retry marker）；forecast 已成功、`state_save_qc` 失败时传 **cohort master id**，见下 |
| `cancelled_manual_retry_required` | `scripts/node22_manual_retry_failed_runs.py`（manual-retry marker） |
| `blocked_journal_predecessor_identity_quarantine` | `confirm-operator-reentry`（§8.7 断路器） |
| `blocked_strict_warm_start_init_state_mismatch` | `confirm-operator-reentry`（strict warm-start 预算） |
| `blocked_operator_reentry_restart_stage_refused` | **不要再签一次**；带外修好 forecast 之前的输入，见下面「已知限制」的 sink 拒绝那条 |
| `blocked_cohort_membership_unprovable` | `scripts/node22_manual_retry_failed_runs.py`（manual-retry marker，打在该 cohort 的 run id 上）；成因见 [`scheduler-dbfree-typed-reasons.md`](scheduler-dbfree-typed-reasons.md)「多成员 cohort 的失败归属」（#2603） |
| `blocked_missing_forecast_output_recompute_exhausted` | `scripts/node22_manual_retry_failed_runs.py`（manual-retry marker）；先查两次重算后输出为何仍不可用，重启点与已知限制见 [`scheduler-dbfree-typed-reasons.md`](scheduler-dbfree-typed-reasons.md)「`missing_forecast_output_recompute_exhausted`」（#3478） |
| `held_reservation_unresolved`（#2668；按 `operator_command` 分流） | `bind-reserved-job`：`sacct` 核实本行 master 后用 `nhms-pipeline bind-reserved-job` 绑定；`triage`：`sacct` 看得到本行作业就 bind，确认已死才 `demote-reserved-job`；`escalate`：带 `sacct` 证据升级；`follow_up_issue` 为 `#2674`（legacy 未版本化 master）时该行只可能是 #2674 之前写下的（当前 writer 一律拒写），同样只能升级、绝不手改 journal。forcing master（#2675）的 `bind-reserved-job` 另加 `--slurm-user` / `--slurm-account`，其 `escalate` 行（外来 owner / comment 冲突）只能升级；`sacct`/`squeue` 里没有任何 master 带本 attempt 的 comment（作业不存在）时，出口是 `demote-reserved-job`（#2682），前置核对与双写风险见 [`held-forcing-absence-exit.md`](held-forcing-absence-exit.md)。步骤见 [`failed-basin-retry.md`](failed-basin-retry.md)「Disposition — completed or running but unbound: the guarded operator bind」与「Disposition — held forcing master: the forcing bind」 |
| `skip_active` / `active_duplicate_pipeline`，且同 source/cycle 的 forecast master 在 `restart_reconcile.reserved_unbound.outcomes[]` 里反复是 `ambiguous_fallback_match`（自 #2668 起列为上一行的 `held_reservation_unresolved`） | **不要** manual-retry、**不要**先 demote；先走 [`failed-basin-retry.md`](failed-basin-retry.md)「Automatic unique fallback on an explicitly comment-less cluster」（#2655），自动绑定不了就 `bind-reserved-job`，见下 |
| 同上症状，但该 master 的 outcome 是 `fallback_no_match`（`match_count=0`；#2655 起窗口里全是别家 key 的 master 也落这里，stall probe **不**压制它，会告警） | 窗口里看不到本行的作业：按 [`failed-basin-retry.md`](failed-basin-retry.md) Disposition 第 3 条做「确认已死」核对（`sacct`/`squeue` + `SubmitLine`），确认后才 `demote-reserved-job` |
| 同上症状，但 outcome 是 `query_unavailable` / `process_unavailable`，或 `journal_quarantined` + `file_journal_reconcile_inventory_migration_invalid`（field `pipeline_jobs`） | 前者是一趟只绑一行的正常收敛，等后续 pass；后者是 `pipeline-jobs/` 下有非 `.json` 残留，移出 journal 根（留备份）。两者都**不要** demote，见下 |

### `active_duplicate_pipeline` + reserved-held forecast master（#2655）

症状：某 cycle 的整批成员每趟都是 `skip_active` / `active_duplicate_pipeline`，后一 cycle
`backfill_deferred_waiting_for_prior_cycle`，两个 source 一起冻结；而该 cycle 的
`job_cycle_<source>_<cycle>_..._forecast` master 在 journal 里是 `status=reserved`、
`slurm_job_id=null`、`reconciliation_reason_class=comment_accounting_unproven`，pass evidence
的 `restart_reconcile.reserved_unbound.outcomes[]` 每趟都给它 `ambiguous_fallback_match`。
成员 hydro_run 停在 `created`，master 又不是终态，所以成员一直被判「在飞」。

处置顺序：

1. 先看该 outcome 的 `fallback_match_basis`（#2655 起才有）：
   - `submitline_exact` 且 `match_count=2`：窗口里有**两个** master 的 `SubmitLine` 都带本行的
     `--comment=nhms_idem:<idempotency_key>`，是真的重复提交；先在 `sacct`/`squeue` 确认另一个 master
     已终态或已取消，再用 `bind-reserved-job` 绑定最后结束的那个 master（#2668），note 里记下另一个 master 的
     id 与 `State`；另一个还在跑就先等或升级。
   - `name_window_count`：窗口里至少有一个 master 的 `SubmitLine` 缺失/无 key/不一致，只能按
     名字+窗口计数；用下面的只读 `sacct` 看是哪一个。
   - 字段**不存在**：计算主机的生产 checkout 早于 #2655，`git pull --ff-only` 后会按 SubmitLine
     精确 key 自动绑定（绑定用的仍是 `slurm_name_window_unique`，不引入新 token）；多行 held 时
     一趟大约只绑一行，见下面的注意事项。
2. 只读核对（不写任何东西）：

   ```bash
   sacct --name nhms_forecast --user <expected_slurm_user> --accounts <expected_slurm_account> \
     --starttime <submission_attempt_started_at> --endtime now \
     --format=JobID,JobName,State,Submit,SubmitLine
   ```

   array-task 行（`<master>_<task>`）的 `SubmitLine` 带 `--comment=nhms_idem:<该行 idempotency_key>`
   就是它自己的作业；`.batch`/`.extern` 行的 `SubmitLine` 为空，不参与判定。
3. 绑定成功（`action=bound`）后，inflight reconcile 按 `sacct` 把 cohort 投影到终态：`COMPLETED`
   的 array **不重算**，成员不再是 `active_duplicate_pipeline`，scheduler 从 forecast 之后的阶段
   继续；该 cycle 跑完后续阶段、判为 complete 后，下一 cycle 才进入 backfill 选择。
4. `demote-reserved-job` 只用于**确认已死**（`sacct`/`squeue` 在该 attempt 窗口内都没有匹配作业）
   的行；对已完成或在跑的作业执行会让整批 cohort 重新 `sbatch`。
5. 自动兜底永远判不出来的行（`ambiguous_fallback_match`，或窗口饱和、每趟都 `query_unavailable`）：
   `sacct` 核实本行 master 后用 `bind-reserved-job`（#2668）绑定，之后按第 3 步收敛。步骤与拒绝码见
   [`failed-basin-retry.md`](failed-basin-retry.md)「Disposition — completed or running but unbound: the guarded
   operator bind」。

注意事项（#2655）：

- **一趟大约只绑一行。** querier 的整次查询时间预算是一个会话共享的，第一行绑定时的 journal
  inventory 扫描就把它用完，同趟其余 held 行报瞬时的 `query_unavailable` /
  `process_unavailable`，在后续 pass 里逐行绑定（4 行约 4 趟）。这是正常收敛，**绝不**因此 demote。
- **`journal_quarantined` + `file_journal_reconcile_inventory_migration_invalid`（field `pipeline_jobs`）**：
  `<journal>/pipeline-jobs/` 下有非 `.json` 残留（如 `*.json.bak-zombie-<date>`），绑定时的扫描拒绝它，
  每次绑定都 fail-closed（held 元组不变）。运维规则：scheduler journal 根下不放任何备份/残留文件
  （先例 #1925）；发现即移出 journal 根并保留备份，**绝不** demote。
- **全是别家 key 的窗口是 `fallback_no_match`**，不是 `ambiguous_fallback_match`；stall probe 只压制
  `ambiguous_fallback_match:comment_accounting_unproven`，所以它会告警。按上表走「确认已死」核对。
- **`SubmitLine` 让兜底查询字节数大约翻倍**：长期 held、`now` 结尾不断变宽的窗口会更早碰到共享的
  2 MiB 字节预算，超出即 fail-closed 为 `query_unavailable`（held、瞬时）。

### `permanent_failure` / `cancelled_manual_retry_required`

失败/取消的 run 不会自己重试。`<run_id>` 取被拦行的 `cohort_run_id`（有则用它，没有才用
`identity.run_id`；出处见 [`failed-basin-retry.md`](failed-basin-retry.md)）。先修掉原因（例如 forcing 回补），再打一次性
manual-retry marker（`FileJournalRetryService.record_manual_repair`，取 cycle 写锁，
run 在飞或不存在时拒绝）：

```bash
/scratch/frd_muziyao/NWM/.venv/bin/python scripts/node22_manual_retry_failed_runs.py \
  --journal-root "$NHMS_SCHEDULER_JOURNAL_ROOT" \
  --run-id "<run_id>" \
  --reason "<why>" \
  --requested-by "<operator>"
# 预览无误后追加 --execute
```

#### forecast 已成功、`state_save_qc` 失败：标记 cohort master（#2584）

blocked candidate 展示的是 hydro run id（`fcst_<source>_<YYYYMMDDHH>_<model_id>`），但失败的
`state_save_qc` 行挂在 **cohort master** 下（`run_id = cycle_<source>_<YYYYMMDDHH>_convert_...`）。
hydro run 已成功时，选择器对 hydro run id 一律拒绝（`no_retryable_failed_job`），这是正确的，不要设法绕过。

1. **取 cohort master id**，二选一：
   - 用 hydro run id 预览一次。拒绝为 `no_retryable_failed_job` 时，预览结果里带只读提示
     `cohort_candidates`：同一 cycle 中 `state_save_qc` 处于失败状态、且记录的成员覆盖该模型的 cohort master，
     每项含 `run_id`、`job_id`、`stage`、`status`、`error_code`、`member_count`，另有一条 `warning`。
     成员关系证明不了的 cohort（成员列表不完整等）不会列出；已被更晚成功的 cohort 取代的 master 也不列出（同一 cycle
     另有更晚的 `state_save_qc` 行已 `succeeded` 且按同一成员规则覆盖该模型，例如重跑记在 `..._full_<model>` 下）；提示读 cycle 受阻时给出
     `cohort_candidates_error`（不是空列表），此时改用下一种办法。脚本**不会**替你换 id。
   - 从 blocked evidence（`state_evidence.pipeline_jobs`）里取。同一 cycle 可能有多行 `stage = state_save_qc`，
     分属不同 cohort（例如 HLJ 那一行 `permanently_failed`、`model_id` 为 HLJ 的模型；另一行 `succeeded`、
     `model_id` 为空，属于另一个 47 成员的 cohort），而且 evidence 投影不带 `cohort_members`。所以只取**同时满足**
     两个条件的那一行的 `run_id`：状态为失败状态（`permanently_failed`、`failed`、`submission_failed` 等），并且
     `model_id` 等于该候选的模型。失败的 `state_save_qc` 行都没有 `model_id` 时，evidence 证明不了成员关系，
     不要从中挑，改用上一种办法的 `cohort_candidates`。两种办法都证明不了时不要猜，等 journal 读恢复后重新预览取提示。
2. **看清重启点再标**（#2600）：marker 让候选从**失败阶段**重启，不再一律从 convert 重跑。
   - 失败阶段为 `parse` / `state_save_qc` / `publish`，且该候选自己的 forecast 产出可证明（它自己的 hydro run 为
     durable success，或有一行写着它的 `model_id` / `run_id` 的 forecast 终态成功行；forecast array master 本身不按
     记录的成员关系归属，归属靠它按模型投影出的 task 行，成员关系 `incomplete` 的行不算）：只重跑失败阶段及其后阶段。上例 `state_save_qc` 失败时
     只提交 `state_save_qc`（单模型约 9 秒），47 个成员的 cohort 也只提交一次 `state_save_qc`，不重算 forecast。
     失败的是否已 `permanently_failed` 不影响，marker 本身就是授权。
   - 失败阶段为 `forecast`：只有找到该模型自己的 forcing witness（forcing 包的 sidecar/manifest），且记录的失败码
     不是 forcing 输入类失败时，才从 `forecast` 重启。forcing 输入类失败指 runtime 拒收 forcing 包的错误码：
     `FORCING_*`（如 `FORCING_PACKAGE_CHECKSUM_MISMATCH`、`FORCING_FILE_CHECKSUM_MISMATCH`、`FORCING_FILE_NOT_STAGED`、
     `FORCING_EMPTY`）及 `SHUD_FORCING_*` / `DIRECT_GRID_*FORCING_*`。witness 查不出坏包，所以这类失败照旧跑整条链，
     让 forcing 包重新生成。
   - 其余情况照旧从 convert 重跑整条链：失败在 `convert` / `forcing`、阶段不可识别、自有 forecast 产出证明不了、
     或新增的重启阶段没过既有的上游产物守卫（forcing witness 缺失、copyback 源缺失等）。守卫不过时 decision 仍是
     `manual_retry_requested`，只是不带 `restart_stage`，evidence 里多一项
     `manual_retry_restart_stage_dropped: {restart_stage, reason}` 说明原因——**不会**因此变成 blocked。
   - 冷启动隔离（`COLD_START_QUARANTINED`）照旧强制从 `forecast` 重跑 native SHUD。
   - strict warm-start 车道（db-free 且 scheduler 给出 strict warm-start 证据时；通常是
     `NHMS_REQUIRE_FORECAST_WARM_START=true`，但该变量为 false 时只有已完成的流水线才跳过 strict 证据，`state_save_qc`
     失败的流水线未完成，所以仍可能进入本车道，见 `scheduler_core._strict_warm_start_for_candidate`）：
     决策后的 manifest 升级**只在**该 run 自己的 `runs/<run_id>/input/manifest.json` 记录的 `initial_state` 与 strict
     选定的 warm-start 状态不一致（或没有该 manifest）时，才把 `state_save_qc` 重启改写成 `forecast` 重启
     （`strict_warm_start_retry_run_manifest_mismatch`）；一致时保留 `state_save_qc` 重启。改写后 forcing witness 找得到
     就从 `forecast` 重跑，只有 witness 查验会 blocked 时才退回整条链，同样不会 blocked。
     失败在 `convert` / `forcing`、不带重启阶段、且该候选没有自有的持久 forecast 产出时（#3619），决策 evidence 带
     `manual_retry_pre_forecast_failure: true`，上述升级的结果**不采用**：retry 保持整条链，不改写成 `forecast` 重启，
     也不经 forcing witness 判定。修复前这种 marker 在本车道会被拦成 `forcing_version_row_absent`。失败阶段在
     forecast 之后的无阶段 retry（自有产出证明不了）不带该键，照旧升级。
   - 已知限制：`state_save_qc` 重启前**不**探测 forecast 产物是否还在；产物已丢失时重启的 `state_save_qc` 会按它自己的
     失败语义失败，再按本节处置。
   - 自有产出可证明、但 forecast 产物实际已丢失或损坏时，marker 每次仍从失败阶段重启。唯一可用的出路是**先把 forecast
     产物恢复到原路径**，再标 marker。工具不支持把已成功的 forecast 行改判为失败，也不支持让 marker 强制整条链
     （`node22_manual_retry_failed_runs.py` 只标失败行，`node22-run-cycle-once.sh` 走同一套决策）；手改 journal 抹掉
     durable 证据是禁止的。产物无法恢复时停下来上报，不要绕过。
   - 核对方式：下一趟 pass 的候选 `state_evidence.restart_stage` 与 basin manifest 顶层 `restart_stage`（链的唯一重启来源）。
3. 用该 cohort master id 预览。先确认预览用的 id 就是第 1 步按提示或 evidence 规则取得的那个 id（不是凭 `would_mark`
   反推出来的），再确认 `decision: would_mark`、`stage: state_save_qc`，然后追加 `--execute`。
4. 下一趟自然 pass 会重跑该 cohort。若 cycle 已出调度窗口（例如 IFS 的旧 cycle），接着用
   `scripts/ops/node22-run-cycle-once.sh --cycle-time <YYYY-MM-DDTHH:MM:SSZ> --source <source> --basin-id <basin_id>`，
   先 `--plan` 核对，再 `--submit`。该 wrapper 加载与 scheduler service 相同的环境（scheduler env、gateway secret、
   `NHMS_PYTHON_VENV_BIN`；`--submit` 缺 secret 即 exit 2），timer 原本 active 时会自动暂停 timer、等在跑的 pass 结束后
   再执行，退出时恢复 timer；执行期间不要手工启动 timer，长时间运行用 `setsid nohup` 脱离终端。退出码与 SIGKILL 后的人工恢复
   见 [`production-ops/known-issues-pipeline.md`](production-ops/known-issues-pipeline.md#85-scheduler-stuck-after-missing-forcing-artifact)
   的 exact-cycle wrapper 说明。

实例（2026-09-23）：`basins_hlj` IFS 12Z 的 `state_save_qc` 提交收到 gateway 502 `SLURM_PARSE_ERROR`
（作业其实已被 Slurm 接收并 COMPLETED），行被标成 `permanently_failed`。对 hydro run id
`fcst_ifs_2026092212_dg_8a34ed2ba8f8dd22f2716405569628a9` 预览被拒；对
`cycle_ifs_2026092212_convert_dg_8a34ed2ba8f8dd22f2716405569628a9` 预览为 `would_mark`，21:10 CST 执行后
55151–55154 全部 COMPLETED，21:34 copyback 到 `/ghdc`，node-27 于 21:49 列出 IFS 2026092212。

自 #2584 起，这类"已越过 gateway 边界、未被证明拒绝"的 `state_save_qc` 提交失败记为 transient 的
`STATE_SAVE_SUBMIT_AMBIGUOUS`（原始错误码在提交失败事件 details 的 `origin_error_code`），会在 `retry_limit`
内自动重试，重试未用完时不需要人工处理。以下两种情况需要走上面的人工出口：

- 重试耗尽：该行被标成 `permanently_failed`、`error_code` 仍为 `STATE_SAVE_SUBMIT_AMBIGUOUS`，调度器判
  `permanent_failure` / `permanent_failure_guard`。只有该行仍停在 `failed` / `submission_failed`（例如那一趟在打
  永久标记前中断）时，reason 才是 `retry_limit_exhausted`。
- 被证明拒绝或未进入 gateway 边界：保留原始错误码，按该码照旧分类；非 transient 码（如 `SLURM_PARSE_ERROR`）同样是
  `permanently_failed` / `permanent_failure_guard`。

### API retry 已退役；无 `slurm_job_id` 的 `pending` 手动重试行（#3157）

`POST /api/v1/runs/{run_id}/retry` 不再提交任何作业：在 400 `INVALID_RUN_ID`、401/403 鉴权和 display_readonly
409 之后，compute_control / dev_monolith / display_readonly 一律返回 409 `CONTROL_PLANE_MANUAL_ACTION_REQUIRED`，
`details` 含 `run_id`、`suggested_action`（指向 `scripts/node22_manual_retry_failed_runs.py` /
`record_manual_repair`）和 `recovery_runbook=node22-control-plane-manual-recovery`；不连 DB、不构造 retry
service 或 gateway，所以进程没有 `DATABASE_URL` 时也是这个 409，而不是 500。受支持的人工重试**只有**上一节的
marker 车道：它在 cycle 写锁内写 `manual_repair_requested` marker，不在进程内写 `pending` 行，也不在进程内 sbatch，
由 scheduler 下一趟 pass 铸出并提交 retry job。

自 #3179 起 `/ops` 与 `/monitoring` 的作业表没有重试控件（任何角色、任何服务模式），页面不会发出这个请求；
发布的 OpenAPI `retryRun` 只声明 409（及 4XX/5XX），没有 2xx 和成功 schema。路由本身作为 409 stub 保留，
供旧调用方与 deny-write probe 得到同样的 401/403/409。看到失败行后，按上一节在计算控制主机上打 marker。

**历史遗留行**：退役前的 API 手动重试先提交一条 `pending` retry 行，再调用 sbatch。两步之间进程被杀、OOM 或重启，
会留下一条 `status = pending`、`retry_count > 0`、`slurm_job_id` 为空、`manual_retry_marker = true` 的行（job id
通常是 `<run_id>_retry_active`）。新代码不会再产生这种行，但历史行可能仍在。它写在哪里决定了它挡住什么：

- **DB 车道**（`ops.pipeline_job`）：唯一的生产写入方曾是 DB 版 retry service 的 `attempt_manual_retry`（该方法 #3157 退役，
  该 SQL retry service 整体已由 #3261 删除，此处为历史说明），只可能出现在带
  `DATABASE_URL` 的 compute_control / dev_monolith 上（例如回滚演练或隔离 E2E；计算角色的生产不连 DB）。marker
  脚本读的是 file journal，**看不到**这条行，所以它不挡 marker 车道；API retry 也已退役，没有东西再因它返回
  `RETRY_CONFLICT`。它挡住的是同一 DB 环境里读 `ops.pipeline_job` 的 active 判定：`pending` 属于 active 集合，
  这些判定会一直把该 run 当作在飞。
- **文件车道**（file journal）：文件车道的孪生提交方法从未有生产调用方（只能经测试的 dependency override 到达），
  生产 journal 里不应出现这种行。如果真的遇到，它会挡住 marker 车道：`pending` 属于 active 集合，该 run 的
  marker 预览会被拒（`decision: refused`、`reason: run_active`、`job_id` 即这条行）。

处置：

1. **先确认 Slurm 侧没有对应作业**。还有一个更窄的子窗口：sbatch 已成功、记账前进程退出。此时行仍是
   `pending` 且没有 slurm id，但 Slurm 上已经有真实作业在跑，提交请求也不带显式幂等键。按 `run_id`、提交时间和该
   run 的工作目录在 `squeue` / `sacct` 中查找。找到在跑的作业时，**等它结束**，不要动这条行，再按其终态处理；
   没法证明不存在时，同样停下来上报，不要猜。
2. **证明 Slurm 侧没有作业后**：
   - **DB 车道**：没有 API 出口。原先能把这种行改成 `cancelled` 的 `POST /api/v1/runs/{run_id}/cancel` 已随 #3394
     退役（生产上本来也没有进程能提供它：display API 只读，计算角色的 API 单元从未启用）；那条从未接入生产的
     stale-pending 过期路径已随 #3157 PR 2 删除。仓内没有任何工具能清理这种行，手改生产库不是被授权的路径：
     保留证据并上报。
   - **文件车道**：本文没有验证过任何 operator CLI 能清理这种行（`demote-reserved-job` / `bind-reserved-job`
     针对的是 accepted-submit reservation，不是手动重试的 `pending` 行）。手改 journal、抹掉 durable 证据是禁止的；
     保留证据并上报。
3. 之后要重跑这个 run，一律走上一节的 marker 车道：先预览，确认 `decision: would_mark` 后再 `--execute`。

### 两类 completed-skip fail-stop：`confirm-operator-reentry`

断路器与预算两类 blocked 的 journal 行是 terminal-success，manual-retry marker
**到不了**它们（`record_manual_repair` 拒绝 terminal-success 行，且 completed skip
在读 marker 之前就返回）。它们的 `retry_policy` 带
`operator_reentry_command: "confirm-operator-reentry"` 与
`recovery_runbook: "node22-control-plane-manual-recovery"`。

```bash
/scratch/frd_muziyao/NWM/.venv/bin/python -m services.orchestrator.cli \
  confirm-operator-reentry \
  --journal-root "$NHMS_SCHEDULER_JOURNAL_ROOT" \
  --source-id gfs --cycle-time 2026-05-21T00:00:00Z --model-id <model_id> \
  --decision blocked_journal_predecessor_identity_quarantine \
  --pin <quarantine_rerun_count> --recorded-init-state-id <recorded_init_state_id> \
  --operator "<operator>" --reason "<why>"
# dry run 默认；核对 receipt 后追加 --attest
# 预算：--decision blocked_strict_warm_start_init_state_mismatch --pin <budget_reentry_count>（不带 token）
```

- 写入一条 `forecast_cycle` pipeline event，`event_type=operator_reentry_confirmation`
  （不是 `retry` / `manual_retry`，不会被当成 manual-retry marker）。
- **一次一授权**：`--pin` 必须等于 rerun 会推动的那个 live 值——
  - 断路器：该模型的 **quarantine rerun 计数**（provenance 命名该模型的 cohort master 数，
    不看终态、不分 token）。它**不是** blocked evidence 里的
    `occurrences`（那是按 token 的带戳计数，只用来判断断路器是否触发）。先不带
    `--attest` 跑一次，从 dry-run receipt 的 `live.quarantine_rerun_count` 读出 pin；
    `--recorded-init-state-id` 取 `recorded_init_state_id`，必须等于 live 记录 token（写侧
    意图前置条件，读侧不再比较 token）。**取这个 token 时第一步的命令要加 `--passes 1`**：
    要的是**当前**这趟的 token。合并 receipt 的值字段虽然已经取自 `last_seen_pass`，但只扫最新
    一趟能让"这条待办现在还在不在"与 token 新鲜度一起确定；token 过期会在 dry run 之前就被拒
    （`reason=recorded_init_state_id_mismatch`），而拒绝消息不会告诉你它只是旧了。
  - 预算：该模型的 **预算重入计数**（预算重入 provenance `strict_warm_start_budget_reentry_model_ids`
    命名该模型的 cohort master 数，不看终态、job id、retry 后缀），不需要 token。它**不是**
    blocked evidence 里的 `attempt`（`attempt` 只决定是否 blocked）。
    先不带 `--attest` 跑一次，从 dry-run receipt 的 `live.budget_reentry_count` 读出 pin。
    **写侧看不到预算是否已耗尽**（#2400 残余，本 PR 不关闭：pin 对了、时间错了）：耗尽前写入的
    确认物在 pin 仍等于计数时一直有效，直到被消费——预算一耗尽就会在没有新签字的情况下放行一次。
    所以只确认**最新** pass evidence 文件当前列为
    `blocked_strict_warm_start_init_state_mismatch` 的目标——第一步的命令加 `--passes 1`（只扫最新
    一趟），取 receipt 里 `decision` 等于该值的 `operator_actions` 条目——并逐字核对 `source_id` /
    `cycle_time` / `model_id`；该模型的 rerun 仍在飞时不要确认。写错（目标、pin 或时机）时停止并
    上报，**不要**再写一条覆盖（旧确认物仍有效）。
  scheduler 只在 pin 严格相等时放行一次。确认物在 rerun **被接受提交**时即被消费：
  provenance 戳在 accepted-submit（reservation）时写入 cohort master，对应计数当场 +1
  （无论 rerun 之后成功、失败，断路器也无论记录了哪个 token，预算也无论 rerun 落在哪个 job-id
  前缀下）。fail-stop 自行重新接管，不需要撤销。
- 拒绝时不写任何字节、打印 `decision=refused` receipt 并 exit 2。`reason` 的全部取值如下
  （#2426：这张表 = **可达**的拒绝，与代码里的 `_refused` 字面量逐字相等，由
  `tests/test_operator_reentry_confirmation.py::test_the_refusal_reasons_are_exactly_the_reachable_ones_the_runbook_lists`
  机械对账；改代码不改这里就会红）：

  <!-- reentry-refusal-reasons:begin -->
  `required_argument_blank`、`cycle_time_invalid`、`pin_invalid`、`completed_identity_absent`、
  `recorded_init_state_id_mismatch`、`breaker_not_engaged`、`pin_mismatch`
  <!-- reentry-refusal-reasons:end -->

  `cycle_time_invalid` = `--cycle-time` 非空但既不是 `YYYYMMDDHH` 也不是 ISO-8601；这条拒绝发生在
  target 构造之前，receipt 只有 `decision` 与 `reason`，**不带** `target` / `pin`（其余各条都带）。
  `pin_invalid` = pin 为负。`--decision` 传了两类之外的值由两个入口的
  `choices` / `click.Choice` 在命令自身之前拒掉（argparse/click 的用法错误，不是本 receipt），
  所以**没有** `decision_not_reentry_eligible` 这条 reason。`recorded_init_state_id_mismatch` 与
  `breaker_not_engaged` 只适用于断路器；`pin_mismatch` 两类都适用（断路器比
  `quarantine_rerun_count`，预算比 `budget_reentry_count`）。断路器的检查顺序为 `breaker_not_engaged` →
  `recorded_init_state_id_mismatch` → `pin_mismatch`，拒绝 receipt 的 `live` 同样带
  `occurrences` 与 `quarantine_rerun_count`；预算拒绝 receipt 的 `live` 带 `budget_reentry_count`。
  journal root 不可信时 stderr 为 `FILE_JOURNAL_INVALID_ROOT: ...`，exit 2。
- 不改 `NHMS_SCHEDULER_RETRY_LIMIT`，也不改两处 forced-resubmit 白名单。

预期 evidence：

- 确认后的下一 pass：该候选进 `candidates[]`，decision 回到
  `retry_journal_predecessor_identity_mismatch` /
  `retry_strict_warm_start_terminal_init_state_mismatch`，`state_evidence` 带
  `operator_reentry_confirmation: {request_id, operator, reason, pin, decision}`；
  断路器几何下该 cycle 保留 backfill 执行槽（不再出现 breaker not-selected 条目）。
- rerun 在飞期间：候选是 active，`submitted_count` 不因它增加。
- rerun 被接受提交后（在飞、完成或失败）：断路器 `quarantine_rerun_count` / 预算
  `budget_reentry_count` 已 +1，pin 不再相等，之后的 pass 不再放行（回到 blocked；Slurm 层失败的
  预算 rerun 可能改落为 `permanent_failure`）。

各决策的判读细节见
[`scheduler-dbfree-typed-reasons.md`](scheduler-dbfree-typed-reasons.md)
（§8.7 断路器）与 [`failed-basin-retry.md`](failed-basin-retry.md)（strict 预算）。

## 改单元前后：drift 探针（`node22_unit_drift_check.py`，#2911）

任何对 `~/.config/systemd/user/` 下 `nhms-*` 单元或 drop-in 的编辑（安装、hotfix、回滚）
**之前和之后各跑一次** drift 探针，把两份 receipt 附到本次操作在 `docs/runbooks/receipts/`
下的运维收据里。探针以 `infra/systemd/node22/MANIFEST.json` 为准逐字节比对已部署文件与仓库
副本，只读：不调 `systemctl`、不在 systemd 目录下写任何字节，receipt 不含文件内容（diff 只打
stdout）。stdout 的 diff 可能带出已部署 drop-in 里的 secret，**不要**把 stdout 的 hunk 贴进
`docs/runbooks/receipts/` 下提交的运维收据，只附 receipt JSON。按执行纪律用活动解释器，**不要**
`uv run`；`--receipt` 必须落在 systemd 目录之外（所在位置或解析后落在其下、已存在但不是普通文件（symlink/目录/FIFO）、父目录不存在或不可检视，都会被拒绝，退出 2）：

```bash
cd /scratch/frd_muziyao/NWM
mkdir -p /scratch/frd_muziyao/tmp/unit-drift
/scratch/frd_muziyao/NWM/.venv/bin/python scripts/node22_unit_drift_check.py \
  --receipt /scratch/frd_muziyao/tmp/unit-drift/$(date -u +%Y%m%dT%H%M%SZ)-before.json
```

- 退出 0（`status: ok`）：每个 manifest 条目都是 `same`，没有 `untracked`。
- 退出 1（`status: drift`）：有条目 `differs`（stdout 打 unified diff）或 `missing`，或
  `untracked` 非空（顶层 `nhms-*.service`/`nhms-*.timer` 或 `nhms-*.service.d/*.conf` 不在
  manifest 里）。备份目录、`*.pre-*`/`*.conf.<date>` 残留、`*.wants/` 与符号链接不计入。
  改单元之前就是 1 时，先把差异回写仓库（更新 `infra/systemd/` 与 `MANIFEST.json`）或确认
  是有意的 hotfix，再动手。
- 退出 2（`status: probe_failed`）：manifest 缺失/为空/畸形或与仓库副本 sha256 不符、systemd
  目录不存在、已部署文件存在但不可读、receipt 被拒或写不出。此时探针结论不可信，先修探针输入；
  receipt 写不出时 `status: probe_failed` 只在 stderr。

## env 备份副本清扫（`node22_env_backup_sweep.sh`，#2918）

`infra/env/` 下的 `*.bak*` / `*.backup-*` / `*.pre-*` 备份副本按
[`infra/env/README.md`](../../infra/env/README.md)「Backup copies」迁到
`~/NWM-presync-backup-<UTC date>/infra-env/`。脚本是纯 bash，不需要解释器，**先 dry-run**：

```bash
bash /scratch/frd_muziyao/NWM/scripts/ops/node22_env_backup_sweep.sh --env-dir /scratch/frd_muziyao/NWM/infra/env
```

- 退出 0：stdout 每个备份副本一行 `plan: <env-dir>/<name> -> <backup-dir>/<name>`，什么都没动。
  核对 plan 行后，同一命令加 `--apply` 再跑一次，用 `mv -n` 迁走（从不删除）。
- 退出 2 且没有任何移动：stderr 说明原因：某个副本仍被 `nhms-*` 单元或其
  `nhms-*.service.d/*.conf` drop-in 的 `EnvironmentFile=` 引用（stderr 点名该单元，先改单元，
  改前后按上节跑 drift 探针）、目标已存在、systemd 目录下一个 `nhms-*` 单元都没有、
  备份目录落在 env 目录 / systemd 目录之下或本身是 symlink、或某个 `EnvironmentFile=` 值
  无法解析（含通配符 `*`/`?`/`[`、`%h` 以外的说明符、或行尾 `\` 续行；stderr 点名单元与该值）。
- `mv` 中途失败或 receipt 写失败也退出 2，但此前的移动已经发生——以 receipt 的 `moved` 为准
  （stderr 也会每次移动打一行 `moved: <name>`）。`mv failed` 后先比较目标与源的大小，再手工删除残留的目标文件（跨文件系统
  ENOSPC 会留下截断的目标文件，之后每次重跑都报 conflict）；0 字节的 receipt 无效。
- 解析范围有限：只读 `--systemd-user-dir` 下磁盘上的单元文件，不看 `daemon-reload` 后实际
  加载的状态、不看非 `nhms-` 单元、不看全局 `service.d/`、不看其他搜索路径；只认字面路径与
  `%h`，其余一律拒绝。`--apply` 之前先用 `systemctl --user show <unit> -p EnvironmentFiles`
  逐个单元交叉核对。
- 两次运行各写一份 `<backup-dir>/sweep-receipt-<UTC>.json`（只含文件名，不含内容；参数错误、
  备份目录被拒、`mkdir`/`chmod` 失败、同一秒已有 receipt 这四种退出不写 receipt，原因只在 stderr），stderr 打印其路径；把 dry-run 与 `--apply` 两份 receipt 附到本次操作在
  `docs/runbooks/receipts/` 下的运维收据里。

## 已知限制

- **Slurm 层失败的 rerun 不会恢复确认物**：计数在 rerun 被接受提交时已经 +1，失败不回退。
  需要再次重入时，重新跑 dry run，用新的 live 计数再确认一次。
- **forcing 见证闸（#1844）**：确认物匹配但该模型没有自己的 forcing 时，候选落到
  forcing 缺失的具名 blocked（reason `forcing_version_row_absent` /
  `missing_forcing_package_uri`），不提交；断路器几何下该 cycle 会持续占用执行槽。确认物
  **没有撤销手段**——先回补 forcing。两条 fail-stop（断路器、strict 预算）同此。
- **确认物与 `--repair-missing-forcing` 互斥**（r2-01；两条 fail-stop 都适用）：同一 cycle
  开着单 cycle 修复时，带 `operator_reentry_confirmation` 块的候选**不会被改判、不提交、
  不消费**，确认物保持待用。证据按车道分：
  - strict warm-start 车道（预算臂，以及落在该车道的断路器重入）：修复策略被调用并拒绝，
    `state_evidence.missing_forcing_repair = {status: rejected, reason:
    operator_reentry_confirmation_present, confirmation: {decision, request_id}}`，候选留在
    上面那个 missing-forcing blocked 上。
  - 非 strict 车道的 §8.7 断路器重入：修复策略**根本不会被调用**（调用点在
    `strict_warm_start is not None` 之内），候选只带见证闸的 missing-forcing blocked，
    **没有** `missing_forcing_repair` 键——结果相同，别去找那个键。
  理由：被改判的 `retry_repair_missing_forcing` 从 `forcing` 阶段重启，而重入 provenance 只在
  forecast cohort 的 reservation 处写；forcing 跑成功才顺带戳到，跑失败就是「真提交了、计数没动、
  确认物还在，且新 run-id 前缀把 stage 域 attempt 打回 0/2 让预算判定失效」——一次签字放行两次
  forecast 重入。所以这条路被整体拒绝，而不是赌 forcing 会成功。
  **正确顺序：先把该模型自己的 forcing 补回来，再让确认过的重入跑**——它从 `forecast` 重启、在
  reservation 处被戳、计数 +1，**恰好消费一次**，之后的 pass 回到 blocked、旧 pin 返回
  `pin_mismatch`。`current-production-ops.md` 里 strict 车道走 `--repair-missing-forcing`
  的处置流程同理：带确认物的候选不走那条通道。

  **"补回来"有前提，别默认就是回补脚本**：`scripts/node22_backfill_forcing_for_model_ids.py`
  是**纯改名工具**——它要求同时给出改名前后两份 registry manifest
  （`scripts/node22_backfill_forcing_for_model_ids.py:605-606`），待办**完全**由改名集推导
  （`discover_work` 在 `:409`，`for rename in renames` 在 `:420-421`；`main` 的
  `resolve_renames → probe_coverage → discover_work` 流水线在 `:648-651`）。
  **只有"该模型的 forcing 以另一个 model id 存在、即改名集非空"时它才有活儿**。不是改名造成的
  forcing 缺失，它返回 `work_item_count: 0`（receipt 字段在 `:705` / `:715`），而这个形状与
  `--forcing-root` 指错、NFS 没挂、环境不对**在条目数上分不开**——所以先读 receipt 的
  `coverage`，见 `current-production-ops.md` §3.1.1。非改名成因是真实存在的：retention 会删除
  primary root 下的 `forcing/<source>/<cycle>/...`（`services/orchestrator/retention_root_admission.py::CYCLE_SCOPED_PREFIXES`、
  `services/orchestrator/retention.py::_collect_cycle_targets`，primary-only 规则见
  `services/orchestrator/retention_root_admission.py::_parts_lie_in_potential_target`），即 fail-stop 生效之后 forcing 仍可能在带内消失。

  **改名集为空时的升级路径**：回补脚本不是通道，`--repair-missing-forcing` 也不是。只能**带外**
  把 forecast 之前的那份输入修好（重新产出该模型的 forcing 包并落进 object store；或修好
  canonical readiness / raw manifest 身份），修好之前确认物保持待用、候选保持 blocked。修好后的
  下一趟自然 pass 让确认过的重入从 `forecast` 重启、被戳、计数 +1，恰好消费一次。
  （retention 的删除前沿是否钉住 blocked / 带确认物的候选**尚未实测**，两个方向都不要断言；
  设计缺口记在 #2412。）

- **§8.7 quarantine 后代与 `--repair-missing-forcing` 互斥**（#2408；未带确认物的候选）：
  strict warm-start 车道上，§8.7 journal-predecessor quarantine 重试
  （`retry_journal_predecessor_identity_mismatch`）落到 missing-forcing blocked 后，修复策略
  同样拒绝改判：`state_evidence.missing_forcing_repair = {status: rejected, reason:
  journal_predecessor_quarantine_present, recorded_init_state_id, expected_init_state_id}`
  （两个 id 即 `journal_predecessor_identity` 里的陈旧前驱 token 与 journal 期望的 token，排查
  用这两个字段），候选留在 missing-forcing blocked 上、不提交。理由同 r2-01：改判后从 `forcing`
  重启，而 quarantine provenance 只在 forecast cohort 的 reservation 处写，forcing 失败就是
  「真提交了、断路器计数没动」。**处置同上**：不用 `--repair-missing-forcing`，先把该模型自己的
  forcing 补回来——改名集非空用 `scripts/node22_backfill_forcing_for_model_ids.py`，否则按上面的
  升级路径带外修复；之后 quarantine 重试从 `forecast` 重启、在 reservation 处被戳并计数。

- **sink 拒绝 `blocked_operator_reentry_restart_stage_refused`**（#1555 round 4）：确认物匹配，
  但候选实际会重启的阶段不是 `forecast`（典型是 canonical 不 ready + raw manifest 就绪触发的
  `convert` 改写）。判定在候选清单构建完成后统一做一次，读候选自己的 `state_evidence`，正向比较
  `== "forecast"`，阶段缺失/`null`/空串以及 `fresh_ingestion.mode == "full_chain"`（run manifest
  会被剥掉 `restart_stage`）一并拒。**不提交、不消费，确认物保持待用**，该 decision 不在两处
  forced-resubmit 白名单里。处置：读 `operator_reentry_sink_refusal.refused_restart_stage` 找到改写
  源头，**带外**修好 forecast 之前的那份输入（canonical readiness index 或 raw manifest 身份），
  下一趟 pass 自己从 `forecast` 重启并消费一次签字。**不要重复签一次**——旧确认物仍然有效。
  **evidence 被有界摘要压过时**：`operator_reentry_sink_refusal` 这个块里只有
  `refused_restart_stage` 被保留（摘要里是同名的行级键），块内**其余字段一律消失**——
  普通拒绝里是 `refused_restart_from_stage` / `effective_restart_stage` /
  `fresh_full_chain` / `confirmation`，确认物损坏那类还多一对 `malformed_confirmation` /
  `confirmation_type`。要看这些字段必须回到未摘要的整份 pass evidence。
  字段与逐项处置见
  [`scheduler-dbfree-typed-reasons.md`](scheduler-dbfree-typed-reasons.md)。
- **候选仍显示 blocked ≠ 确认物未生效**：先看 dry-run receipt 的 live 计数是否已 +1（file
  journal 的 `hydro_run` 在同一 `run_id` 重跑时不更新，#2397，即使 rerun 拿到正确 lineage
  候选也仍显示 breaker-blocked）；已 +1 就**不要重复确认**——除非该 rerun 已到失败终态且
  operator 仍要重入，此时重新跑 dry run，用新的 live 计数再确认一次。**rerun 在飞期间不要写
  新的确认物**：写侧不检查在飞状态，按新计数写下的确认物会在该 rerun 结束后放行下一次。
- **`recover-released-identity-blocked-reservation` 列表模式的逐行隔离**：receipt 的
  `skipped[]` 只覆盖 flat `pipeline-jobs/` 行在首轮扫描与逐 cycle 确认 replay 中的"单行内容
  校验"类原因（`ROW_CONTENT_SKIP_REASONS`），逐行跳过、按 `(path, reason)` 去重，同 cycle 的
  wedged 行照常列出；cycle 的 `journal/` 日志或 `latest/` 视图损坏不属于"行"，照旧 raise；预算拒绝、不可读、containment 类故障照旧 fail closed。
  没有 cycle scope 时走的 unscoped 全树 fallback **不隔离**，受 `full_tree_replay`
  预算契约约束，生产规模下会先撞预算。
