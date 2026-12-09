**分册：如何判断是否卡住**

本页是当前生产值守手册的 §6 分册（#1103 拆分，正文逐字保留）。
索引与全部分册入口见 [`../current-production-ops.md`](../current-production-ops.md)。
本页里在计算控制主机上执行的步骤都以生产用户执行；是哪台主机、怎么进入见 [`w2-w3-compute-topology.md`](../w2-w3-compute-topology.md#1-主机与角色) §1。

## 6. 如何判断是否卡住

先分清三种状态：

- 正常运行：计算角色的 Slurm 队列里有 active job，或 node-27 autopipe 正在本轮 ingest；
  `/home/nwm/autopipe-logs/autopipe.log` 周期性刷新。
- 等下一 cron tick：Slurm queue 空，autopipe 最近一轮 `rc=0`，DB 中没有新的
  un-ingested runs。
- 真实卡住：autopipe 多轮非 0、同一 run 反复 failed，public `/health` 失败，
  或计算角色的 Slurm 作业 terminal 后 shared object-store/published 不更新。

`/ops` 页面判断不了第三种里"计算侧被拦住"的那一类（#3607）。它的阶段、作业、成功率都读
`ops.pipeline_job`，而这张表只由 node-27 按 run 导入（要有 run 目录和 `manifest.json`）。在计算侧被
拦住或永久失败的 cycle——例如 convert 永久失败——没有可导入的 run：`/ops` 上它的各阶段显示为
`pending`，作业列表为空，成功率的分母里也没有它，和"还没轮到"看起来一样。这类 cycle 的权威入口在
计算侧：停摆探针的告警邮件（点名卡住的 cycle，见 §6.2.6）和计算控制主机上的
`list-operator-actions`。页面标题下有一句同样意思的说明。

推荐检查顺序：

```bash
date '+%F %T %Z'

# node-27 ingest/display
ssh -p 32099 nwm@210.77.77.27 \
  'tail -n 120 /home/nwm/autopipe-logs/autopipe.log &&
   curl -fsS --max-time 5 http://127.0.0.1:8080/health &&
   curl -fksS --max-time 5 https://test.nwm.ac.cn/health'

# 计算控制主机，生产用户（Slurm 队列与 slurm-gateway）
squeue -u "$USER" -o "%.18i %.20j %.2t %.10M %.10l %.6D %R" &&
  pgrep -af "[s]ervices.slurm_gateway"
```

If public health fails but local `127.0.0.1:8080/health` succeeds, inspect nginx
proxy target and certificates. If local health fails, restart with
`bash scripts/ops/start-display-api.sh` from `/home/nwm/NWM` and read
`/tmp/display-api.log`.

### 6.1 No-progress circuit（跨 pass 重复同一理由的证据标记，#1118）

调度器每个**完整 pass** 会统计"同一主体连续报同一 no-progress 理由"的次数，
达阈值即在证据里开闸。**纯观测**：不改调度决策、不停重试、不新增终态。

阈值 `NHMS_SCHEDULER_NO_PROGRESS_CIRCUIT_PASSES`（默认 3；`<= 0` 完全禁用——
不写状态文件、evidence 无该键、零日志）。跨 pass 计数落在
`<evidence_root>/no-progress-tracker.json`（oneshot 每 tick 新进程，内存计数
活不过一个 tick）；该文件不以 `scheduler_` 开头，retention 归 `unrecognised`
永不删除。

pass evidence 顶层 `no_progress_circuit` 块：

```json
{
  "threshold": 3,
  "tracked": 4,
  "state_reset": "missing",
  "open": [
    {
      "subject_kind": "job",
      "subject_id": "job_cycle_gfs_2026071200_forecast_fixture_forecast",
      "reason": "query_unavailable:comment_accounting_unproven",
      "consecutive_passes": 3,
      "first_pass_id": "scheduler_2026081812_...",
      "last_pass_id": "scheduler_2026081814_..."
    },
    {
      "subject_kind": "candidate",
      "subject_id": "gfs:2026-07-12T00:00:00+00:00",
      "reason": "blocked:state_snapshot_index_prior_checkpoint_missing_after_history",
      "consecutive_passes": 3,
      "first_pass_id": "scheduler_2026081812_...",
      "last_pass_id": "scheduler_2026081814_...",
      "operator_action_required": true
    }
  ],
  "truncated": 0
}
```

- `tracked` = 本 pass 在跟踪的 (主体, 理由) 条目数；`open` 只列到阈值的，按
  次数降序**最多 50 条**，多出的计在 `truncated`。
- `state_reset` 只在状态文件缺失（`"missing"`，首次启用即如此）或损坏
  （`"corrupt"`）时出现，两者都只是从零重算，**不会让 pass 失败**。健康期
  每个完整 pass 都会重写状态文件，所以稳态下这个键不该再出现。
- `operator_action_required` 只在该候选行自己带 #1152 三态判据时随行出现。
- `state_write_failed: true` = **本 pass 的计数没落盘**（tracker 写盘失败），
  下一 pass 会从最后一次成功落盘的值接着数，本 pass 白数一轮。出现即查
  evidence_root 权限/挂载，以及是否有残留的 `no-progress-tracker.json.tmp`
  （非常规残留——符号链接、空目录——会被下一 pass 自动清掉；非空目录或异主
  文件要人工清）。同时会有一条
  `SCHEDULER_NO_PROGRESS_CIRCUIT_STATE_WRITE_FAILED` 日志。
- **超出 evidence 字节预算的 pass 上该块会被整块丢弃**（它是两道字节门里第一个
  被舍的项，以保证尺寸裁决、既有键裁剪与 pass 终态都与本功能不存在时逐字相同）。
  此时写进调度器 stderr 文件的聚合 WARNING 与状态文件里的计数都不受影响——按下面的 grep
  走，别以为"没这个块=没开闸"。

人工核查（每个开闸的完整 pass 写一条聚合 WARNING）。这一行写到调度器的 stderr，而 unit 把 stderr
改道到文件（`infra/systemd/node22/nhms-compute-scheduler.service` 的 `StandardError=append:`），
**不进 journal**：`journalctl --user -u nhms-compute-scheduler.service` 里只有 user manager 的
Starting / Finished 行，不带 `--user` 则什么都没有。自动告警不靠这一行，由 §6.2 的停摆探针读
`no-progress-tracker.json` 承担（判决 `no_progress_circuit_open`）。

```bash
# 计算控制主机，生产用户
ERR=/scratch/frd_muziyao/nhms-prod/workspace/scheduler/logs/nhms-compute-scheduler.err
TZ=UTC ls -l --time-style=+%FT%TZ "$ERR"                  # 先看这个文件最后一次写入是什么时候
grep SCHEDULER_NO_PROGRESS_CIRCUIT_OPEN "$ERR" | tail -n 3
```

这个文件的行**没有时间戳**，文件也不轮转，所以没有"最近 24 小时"这样的时间窗：先用文件的最后修改
时刻判断近期有没有写入，再用行内每个 subject 的 `last=<pass_id>`（pass id 形如
`scheduler_<YYYYMMDDHH>_…`）对时间。旧行会一直留在文件里。2026-11-29 的只读实测见
[`../receipts/2026-11-29-issue-3443-no-progress-token-location.md`](../receipts/2026-11-29-issue-3443-no-progress-token-location.md)：
文件里的 token 行全部写于 2026-11-23 切换之前，切换以来闸没有开过。
那份切换之前的文件已在同一天整体移走（#3477，
[receipt](../receipts/2026-11-29-issue-3477-scheduler-stderr-archive.md)）：它现在是同目录下的
`archive/nhms-compute-scheduler.err.through-20261122T064406Z`，当前的 `.err` 自 2026-11-29T08:18:57Z 起重新
开始，只有计算控制主机写的行。这是一次性的移动，不是轮转。

**`consecutive_passes` 数的是完整观察 pass，不是 timer tick**：早退、prelock
阻塞、lock 争用、资源中止的 pass 既不计数也不清零（它们的候选列表本就是空的，
在那里观察等于把计数误清零）。所以墙钟跨度可能明显大于同数 tick——不要拿
`first_pass_id`/`last_pass_id` 的时间差除以 tick 间隔来反推。

同样的 gap 还有 **adapter 级**的一层：某个 pass 里适配器的源整个缺席（reconcile
段报错只写 `reserved_unbound_error`、dry-run），该适配器名下的条目**原样保留**
（不计数也不清除），`last_pass_id` 就此冻结。所以读条目时对一下产物自己的
`pass_id`：**`open` 条目的 `last_pass_id` 落后于本 pass 的 `pass_id`，说明这条
是陈旧观测**（当前 pass 根本没看到该主体，只是没被清除），别当成"这一轮又卡了
一次"。WARNING 行里的 `last=` 字段就是给这个对账用的。

`reason` 的三类来源与下游处置：

| reason 形状 | 来源 | 去哪儿处置 |
|---|---|---|
| `blocked:<candidate reason>`，且条目带 `operator_action_required: true` | #1152 predecessor-pending 三态判据 | [`scheduler-dbfree-typed-reasons.md`](../scheduler-dbfree-typed-reasons.md)（`self_heal_expected` / `backfill_predecessor_state` 一节） |
| `<action>:identity_mismatch_blocked` / 相关 identity 尾迹 | #1173 identity 阶梯（streak ≥ 3 自动放行为 `identity_mismatch_released`） | [`failed-basin-retry.md`](../failed-basin-retry.md) § `identity_mismatch_released`；本文 §8.5 是同一条线的配置口径 |
| `query_unavailable:comment_accounting_unproven` | #1116：本集群不存 job comment，reserved 行**设计性永久**扣着 | [`failed-basin-retry.md`](../failed-basin-retry.md) §"Reserved rows held by `comment_accounting_unproven`"——**必须人工处置**，无自动出口 |

开闸只说明"这个主体连续 N 个完整 pass 没动过"，不判定谁对谁错；先按上表定位
到下游 runbook，再决定动不动手。

### 6.2 调度器停摆探针 `nhms-node22-scheduler-stall-health`（#2570）

计算角色的 DB-free 调度器卡住时以前**没有任何出口会响**：`no_progress_circuit`
只往调度器的 stderr 文件打一行（§6.1），`resource_limit_blocked` 只落产物，
`monitoring.py` 在没有 `DATABASE_URL` 的计算控制主机上根本起不来。本探针补上这条出口。

形状与 file-provider refresh 探针同构：**本机、DB-free、只读、有界、固定优先级
判级、非健康即非零退出**。出口 = 非零退出 → failed unit + journal + receipt +
本节巡检行。本单元与另外七个 oneshot 单元（清单以
`tests/test_node22_unit_failure_alert.py` 的 `WIRED_UNITS` 为准）已接 `OnFailure=` 到
`nhms-node22-unit-failure-alert@.service`（#2914、#3121、#3359），失败即寄出该单元最后 30 行
journal；mail lane 按 `infra/env/node22-unit-failure-alert.example` 配置，env 文件
权威行见 `infra/env/README.md`。

- 脚本：`scripts/node22_scheduler_stall_health.py`（stdlib only，可从部署树之外
  staged 运行）
- 单元：`infra/systemd/nhms-node22-scheduler-stall-health.{service,timer}`，
  `OnCalendar=*:03/15` + `RandomizedDelaySec=60`；装在计算控制主机上（生产用户的 user manager）
- 证据根：`NHMS_SCHEDULER_STALL_EVIDENCE_ROOT`（默认
  `/scratch/frd_muziyao/nhms-prod/workspace/scheduler/evidence`，与
  `NHMS_SCHEDULER_EVIDENCE_ROOT` 同址，**只读**）
- receipt：`NHMS_SCHEDULER_STALL_RECEIPT_ROOT/latest.json`（默认
  `/scratch/frd_muziyao/nhms-prod/workspace/scheduler-stall-health/receipts`）。
  **刻意不落在证据根下**，否则探针自己的产物会进 readiness discovery 与
  pass-evidence retention 的扫描面；配错即退出码 2。
- 退出码：`0` 健康 / `1` 告警 / `2` 配置拒绝（判级前 fail-closed，此时**不读任何
  产物、不调用 systemctl**）。

判级是**首个匹配者胜**的固定优先级：读不了就不能判级（完整性最先）→ systemd 侧
（lane 死了的话产物侧一切陈述都是几小时前的）→ 产物侧 → tracker。`ok` 只在无任何
条件匹配时可达，**证据缺失绝不回落到 `ok`**。

手动跑一次（只读，不需要装 unit）：

```bash
# 计算控制主机，生产用户
/scratch/frd_muziyao/NWM/.venv/bin/python \
  /scratch/frd_muziyao/NWM/scripts/node22_scheduler_stall_health.py --json
```

上面这条会**覆盖生产 receipt**（`latest.json` 无条件写，没有跳过开关）。对任意证据目录
做**不留痕回放**（验证新规则、复盘历史产物）时把 receipt 根指到 scratch：

```bash
# 计算控制主机，生产用户（systemd 侧的两条 systemctl --user show 读这台主机上的调度器单元，见下）
NHMS_SCHEDULER_STALL_EVIDENCE_ROOT=/path/to/evidence-copy \
NHMS_SCHEDULER_STALL_RECEIPT_ROOT=/tmp/stall-replay-receipts \
  /scratch/frd_muziyao/NWM/.venv/bin/python \
    /scratch/frd_muziyao/NWM/scripts/node22_scheduler_stall_health.py \
    --json --now 2026-09-27T03:18:31Z
```

- tracker 没有单独的路径变量：固定读 `<证据根>/no-progress-tracker.json`，缺失按
  「无 tracker」处理、不报错。
- receipt 根**不得**在证据根之内（退出码 2），只会新建 `latest.json`（0600，目录 0700）。
- 回放历史产物必须带 `--now`（取产物时代的时刻）：否则第 7 档 `evidence_stale` 先命中，
  第 8–12 档看不到。`--now` 只有 CLI、没有环境变量。
- systemd 侧只有两条 `systemctl --user show`（只读），**跳不过**：不改
  `NHMS_SCHEDULER_STALL_SYSTEMCTL` 时第 2–5、7 档反映的是**此刻活着的**调度器单元，
  与被回放的产物无关；配了 `--now` 的历史回放里 `LastTriggerUSec` 相对 `--now` 的 age
  为负，不会触发第 5 档。要彻底隔离，把该变量指向一个只回显健康属性的桩脚本。

#### 6.2.1 十五档 verdict 的处置

下面每档的五级标题就是探针 receipt/stderr 里 `runbook=` 指针的锚点，标题文本即锚点
id（小写字母与连字符，渲染器 slug 后不变），改标题等于改探针的对外指针。

##### stall-probe-failed

**1. `probe_failed`** —— 运行期证据不可信，本 tick 不可判级。成因：`systemctl`
查询失败/输出不可解析、产物超 `MAX_EVIDENCE_BYTES`（5 MB）/软链/非普通文件/坏
JSON/缺 `started_at`、tracker `schema_version` 不匹配或条目残缺、证据根列不出、
**目录枚举触顶 `NHMS_SCHEDULER_STALL_MAX_ENTRIES_SCANNED`**。
处置（计算控制主机）：读 receipt 的 `errors[]` 与 `evidence.unreadable[]` 定位到具体文件名；
触顶那条说明证据根条目数超界，先确认 retention 作业
（`scripts/node22_scheduler_evidence_retention.py` + 它那对 timer/service）还活着，
再决定抬阈值还是清积压。默认上限自 issue 3120 起为 65536（原 4096）：2026-11 的触顶
不是 retention 作业死了，而是 catch-up 期间每天 150-245 个产物的爆发（全部在 90 天
保留窗内）。**不要**因为看不懂就抬阈值
把它压成 `ok` —— 枚举触顶后排序余量论证失效，判级结果不可信。
`errors[]` 里若是 `timer: systemctl returned no UnitFileState`，**通常意味着
`nhms-compute-scheduler.timer` 的 unit 文件被删了**（`systemctl show` 对不存在的
unit 仍退出 0，只是 `UnitFileState` 为空）：按下面第 2 档的恢复段落处置，而不是当成
探针自身故障。

`errors[]` 里若是 `… is N minutes after now, beyond the 5-minute tolerance`（#3484）：timer 的
`LastTriggerUSec`，或最新一份 pass 产物的 `started_at`，比探针的 `now` 晚了超过 5 分钟
（receipt 的 `timer.future_tolerance_minutes` / `evidence.future_tolerance_minutes`）。年龄只和上界比，
未来的时刻算出来是负数，永远不会超界，所以探针不判级而报这一档；pass 正在跑时也一样报。
这不是调度器停了，是时钟或时区对不上：

```bash
# 计算控制主机
timedatectl show -p Timezone -p NTPSynchronized      # 时区应是 Etc/UTC，NTP 应已同步
date -u +%FT%TZ                                      # 和 receipt 的 generated_at、errors[] 里的时刻对一下
```

时钟修好之前这一档每个 tick 都会报，**不要**为了让它变回 `ok` 去改产物或重启 timer。

##### stall-timer-not-enabled

**2. `timer_not_enabled`** —— `nhms-compute-scheduler.timer` 的
`UnitFileState != enabled`。最狠的一档：重启后仍然死。
处置（计算控制主机）：确认是不是有人 `systemctl --user disable` 过；恢复见
[`../current-production-ops.md`](../current-production-ops.md) §3.1 的调度器
启停段落。

##### stall-timer-stopped

**3. `timer_stopped`** —— timer `ActiveState != active` **且 service 也不在跑**。
lane 现在不会再触发。合取项是**保守**写法，不是「timer 在飞时会 inactive」——
实测 timer 在整趟 pass 期间**始终 `active`**（`SubState` 在 `running`/`waiting`
间摆），`list-timers` 的 NEXT 显示 `-` 只是 active 期间不计 realtime next elapse。
exact-cycle wrapper（`scripts/ops/node22-run-cycle-once.sh`）持有 timer 期间报
`timer_stopped` 属预期：它会暂停 timer、等 pass 结束、跑完再自己恢复 timer（见
[`known-issues-pipeline.md`](known-issues-pipeline.md#85-scheduler-stuck-after-missing-forcing-artifact)
的 exact-cycle wrapper 说明）。
state-index 自动剪枝（`nhms-scheduler-state-index-prune.service`，每日 06:30 UTC，#3121）
持有 timer 期间报一次 `timer_stopped` 同样属预期：它停调度器与 provider-refresh 的 timer、
等在飞 pass 结束后 enforce，再自己恢复它停掉的 timer；冻结窗口是在飞 pass 的剩余时间（等待上限 5 h）
加闸门与 enforce，撞上长 pass 时可达数小时（见
[`known-issues-state-index.md`](known-issues-state-index.md#812-state-index-容量与-prune-retention2548)
的"自动剪枝"）。
下面的处置在计算控制主机上执行（wrapper、自动剪枝与调度器 timer 都在这台主机上）。
处置：start 之前先确认没有 wrapper 在跑（`pgrep -u "$(id -u)" -f '^(/[^ ]*/)?bash( -[^ ]+)* [^ ]*node22-run-cycle-once\.sh( |$)'`）——有就等它
退出，不要手工 start；再确认自动剪枝没在跑（`systemctl --user is-active nhms-scheduler-state-index-prune.service`
必须是 `inactive` 或 `failed`）——在跑就等它自己恢复，不要手工 start。两者都不在跑时，查 journal 里 timer 最后一次状态
跃迁，再按 §3.1 恢复（wrapper 或自动剪枝被 SIGKILL/OOM 打断后 timer 会一直停着，也走这条；
自动剪枝只 start 它停掉的 timer，判断依据见它 journal 里的 `timer_stopped` / `timer_restored`）。

##### stall-scheduler-service-failed

**4. `scheduler_service_failed`** —— service 的 `Result != success`。
**没有失败值允许表**：systemd 对 oneshot 的取值域含 `exit-code`/`signal`/
`timeout`/`core-dump`/`resources`/`protocol` 等，本机（#2570，2026-09-23 记录）只实测到过 `success`，
所以判据是「非 `success` 即报」。
处置（计算控制主机）：`journalctl --user -u nhms-compute-scheduler.service -n 20` 只给 systemd 的
起止行、`Failed with result '…'` 和退出码；调度器自己的输出不进 journal，在它的 stderr 文件里。
那个文件的行没有时间戳，尾部不一定属于上一趟，所以先看它的最后修改时刻：

```bash
# 计算控制主机，生产用户
ERR=/scratch/frd_muziyao/nhms-prod/workspace/scheduler/logs/nhms-compute-scheduler.err
TZ=UTC ls -l --time-style=+%FT%TZ "$ERR"
tail -n 200 "$ERR"                                        # 修改时刻不早于那一趟的开始时刻，末尾才是那一趟写的
```

拿这个修改时刻和 journal 里那一趟的 `Starting …` 行比（`ls` 这一行给的是 UTC；journal 默认按主机
时区显示，加 `--utc` 对齐）：

- 不早于开始时刻：那一趟往 stderr 写过东西，文件末尾是它写的（200 行里靠前的可能是更早的旧行）。
- 早于开始时刻：那一趟没有往 stderr 写过任何东西（systemd 侧起不来，或进程没报错就被信号杀掉、
  超时）。失败原因只有 journal 里的 result 和退出码，文件尾部全是旧行。

不要拿 `Failed with result` 那一行的时刻比：traceback 先写进文件，进程退出后 systemd 才记失败，
有效的尾部总是不晚于它。

`resources` 一类多半是 Slurm 侧，转
[`../failed-basin-retry.md`](../failed-basin-retry.md)。

##### stall-scheduler-not-triggering

**5. `scheduler_not_triggering`** —— `LastTriggerUSec` 超过
`NHMS_SCHEDULER_STALL_MAX_TRIGGER_AGE_MINUTES`（默认 360 分钟）**且 service 当前
不在跑**。timer 从未触发过（`LastTriggerUSec` 为空）时同判此档。
后半个合取项是必须的：一趟实测 193 分钟的健康长 pass 期间 `LastTriggerUSec`
自然会老。
处置（计算控制主机）：`systemctl --user list-timers nhms-compute-scheduler.timer` 看 NEXT；
若 timer 活着却不触发，查 user-systemd 的 `daemon` 是否被重新执行过。

##### stall-evidence-unavailable

**6. `evidence_unavailable`** —— 证据根下**没有任何治理终态 pass 产物**。
与第 7 档刻意分开：这是「从来没写过」，不是「写过但很旧」。
处置（计算控制主机）：确认 `NHMS_SCHEDULER_EVIDENCE_ROOT` 与探针的
`NHMS_SCHEDULER_STALL_EVIDENCE_ROOT` 指向同一目录；再确认 retention 没有把整个
目录清空（`retention/` 子目录里有它自己的 receipt）。

##### stall-evidence-stale

**7. `evidence_stale`** —— service 当前**不在跑**，且最新终态产物的 `started_at`
超过 `NHMS_SCHEDULER_STALL_MAX_PASS_AGE_MINUTES`（默认 360 分钟）。
这是**独立兜底**：timer 照常触发、service 每次秒退不写产物时，systemd 侧四个信号
全绿而产物断流。「service 不在跑」是结构性闸门，不靠「360 > 实测最长 193.9」的
数值侥幸。
处置（计算控制主机）：`journalctl --user -u nhms-compute-scheduler.service --since -6h` 只能确认
每趟的起止时刻；为什么每趟都提前 return（多半是 preflight 或 lock）要看调度器的 stdout 文件
`/scratch/frd_muziyao/nhms-prod/workspace/scheduler/logs/nhms-compute-scheduler.log`：每趟末尾有一行
汇总 JSON，`passes[0].status` 就是这一趟的终态（`tail -n 5` 即可）；报错在同目录的 `.err`，
读之前同样先按上面第 4 档的做法核对它的最后修改时刻。

##### stall-pass-limit-blocked

**8. `pass_limit_blocked`** —— 回看窗口
`NHMS_SCHEDULER_STALL_LIMIT_LOOKBACK_MINUTES`（默认 120 分钟）内**存在**某趟
`status == "resource_limit_blocked"`。**窗口存在性**判定，不是「最新一趟」定点
判定：该状态只在那趟是最新期间成立（实测空闲态 4.5–27 分钟），定点判定配上 15
分钟探针周期几乎观测不到。这档压在后四档之上，因为那趟产物本身已降级（`counts`
缺键），诊断窗口最窄。
处置（计算控制主机）：receipt 的 `signals.resource_limit_pass_names` 列出窗口内这几趟产物的文件名
（有界，超出部分计入 `resource_limit_pass_names_truncated`；
`signals.resource_limit_passes_in_window` 是总数），在证据根下逐个打开，
读 `limit` 块，转
[`../scheduler-dbfree-typed-reasons.md`](../scheduler-dbfree-typed-reasons.md)。
写入方在回退前先把候选列表摘要（`evidence_compaction.mode: non_blocking_summary`，
保留真实 status）依次按 indent-2、compact 各试一次（#3170），两种都放不下才回退。
回退产物的 `limit.lane_bytes`（#3170）列出摘要载荷里最大的至多 10 个顶层键及其
单独 indent-2 序列化字节数，按字节降序，据此判断是哪条 lane 撑爆了 5 MB。
`limit` 被末级压缩到只剩 `reason` 时没有该键。

##### stall-lock-contended-persistent

**9. `lock_contended_persistent`** —— 连续 ≥ `NHMS_SCHEDULER_STALL_LOCK_PASSES`
（默认 5）趟 `status == "lock_contended"`。单趟是常态噪声（实测 276 趟里 1 趟），
连续才是形状：证据根现存三份人工清锁凭据
（`stale-lock-clear-issue882-20260706T072555Z.json` 等），说明这事发生过至少三次。
这档其它信号都覆盖不到 —— 产物照常新鲜、没有阻塞候选、tracker 也不长。
处置（计算控制主机）：先读 receipt 的 `signals.lock_contended_reason`（#3164）。租约守卫因配置拒绝
时写的也是同一个 `lock_contended` 状态，只有这个字段能把它和普通争用分开；它只取
**最新一趟**的 `lock.reason`，最新一趟不是 `lock_contended` 时为 null，不影响判定、
退出码与锚点：

- `retired_lock_guard_mode_key:<KEY>` —— 调度器 env 里只剩已退役的旧键
  （`NHMS_SCHEDULER_FILE_LOCK_GUARD_MODE`，#3146），守卫 fail-closed。在调度器 env
  里设上报文点名的 `<KEY>`（当前即 `NHMS_SCHEDULER_LEASE_GUARD_MODE`），在 pass 边界
  生效；**不要清锁**，锁并没有被占。
- `unsafe_lock_guard_mode` —— `NHMS_SCHEDULER_LEASE_GUARD_MODE` 的值不认识。改成
  `atomic` 或 `flock`，同样在 pass 边界生效；也不要清锁。
- 其它非 null 值（如 `unsafe_lock_symlink`、`unsafe_lock_parent_directory`、
  `unsafe_lock_not_regular_file`、`unsafe_lock_too_large`、`unsafe_lock_not_scheduler_owned`）
  —— 租约守卫因锁路径本身不安全而拒绝，也不是普通争用。按
  [`../node22-control-plane-manual-recovery.md`](../node22-control-plane-manual-recovery.md)
  检查锁文件与其父目录的实际形状，确认后再处置；不要盲目清锁。
- null —— 普通争用，按 [`../node22-control-plane-manual-recovery.md`](../node22-control-plane-manual-recovery.md)
  的人工处置流程核对锁主，再决定是否清锁，并照既有形状把凭据落成
  `stale-lock-clear-<issue>-<ts>.json`。

**探针自己绝不清锁**。

##### stall-scheduler-root-blocked

**10. `scheduler_root_blocked`** —— 第 10 档共用的 preflight-blocked run（见下）跨度
≥ `NHMS_SCHEDULER_STALL_ROOT_BLOCKED_MINUTES`，且**最新一趟**的 `execution_boundary`
**恰为** `scheduler_root_preflight_blocked`（DB-free 调度器在拿锁之前的 root preflight
拒绝了本趟）。这类产物没有 `progress_guard`、`counts` 全 0，在计数 streak、时间闸门与
frontier 里一律是中性、被跳过，receipt 的 `passes.neutral_count` 照常计它们 ——
2026-10-13 起每一趟都是这种形状，探针却一直报 `ok`（#2912）。

**第 10 档共用的 preflight-blocked run（#2969）**。writer 在挑候选之前、写
`progress_guard` 之前退出的 `preflight_blocked` 边界有四个会落盘，四个都是中性，四个都
零提交；探针把它们当成**一条** run 量，按**最新一趟**的边界选处置：

| 最新一趟的 `execution_boundary` | verdict | 本节锚点 |
|---|---|---|
| `scheduler_root_preflight_blocked` | `scheduler_root_blocked` | `stall-scheduler-root-blocked` |
| `db_free_runtime_preflight_blocked` | `scheduler_db_free_runtime_blocked` | `stall-scheduler-db-free-runtime-blocked` |
| `scheduler_rollback_fence_prepared` | `scheduler_rollback_fenced` | `stall-scheduler-rollback-fenced` |
| `db_free_registry_blocked` | `scheduler_registry_blocked` | `stall-scheduler-registry-blocked` |

- run = 从最新一趟起、`execution_boundary` 是上表**任一**边界（精确字符串相等）的连续
  趟；四个边界之间互换**不截断** run。修好 `/scratch` 的 root 而 `/ghdc` 仍未挂载时，
  lane 从 `scheduler_root_preflight_blocked` 翻到 `db_free_runtime_preflight_blocked`，
  run 接着量，verdict 当即换成 `scheduler_db_free_runtime_blocked`，**不会**回到 `ok`；
  反向翻转同理。
- 截断 run 的：豁免边界 `scheduler_timing_level_unrecognised`（拿锁前、中性，但产物从不
  落盘，无 run 可量）、`scheduler_progress_guard_blocked`（自己写 `progress_guard`，不是
  中性）、没有 `execution_boundary` 的旧产物、所有走到候选阶段的趟（含带 guard 的
  `evidence_preflight_blocked` / `slurm_preflight_blocked` / 裸 `preflight_blocked`，它们
  由 `submission_stalled` 的计数 streak 管）。最新一趟不在 run 里时 run 为空，lane 恢复
  后不会凭历史告警；单趟偶发拒绝的跨度是 0，不报。
- 阈值四档共用 `NHMS_SCHEDULER_STALL_ROOT_BLOCKED_MINUTES`（默认 60 分钟；下限 10 = 两个
  timer 间隔，上限与时间闸门同为 `(SCAN_LIMIT - 12 - 1) × 5`，越界退出码 2）；变量名不改，
  已部署的 drop-in 含义不变。
- 只走 ordering-safe 前缀（`streak_window`），所以上限借用时间闸门的可达上限。
- 四档同处第 10 档：都从最新一趟起量，最新一趟只有一个边界，所以四档互斥。压在
  `submission_stalled` 之上：这些趟在计数 streak 里是中性的，它们背后的老 blocked 趟仍可能
  凑够计数，但那描述的是 preflight 开始拒绝**之前**的 lane。`timer_stopped`、
  `pass_limit_blocked` 等更高档照旧压过它们。
- 中性形态不变（#2912 design 否决了新的非中性 shape）：`passes` 五类计数、计数 streak、
  时间闸门与 frontier 都与以前完全一样。

receipt 顶层块 `preflight_blocked_run`（每档 verdict 都写，含 `ok` 与 `probe_failed`），
**第 10 档按它判级**：

| 字段 | 含义 |
|---|---|
| `passes` | run 的趟数；最新一趟不在 run 里时为 0 |
| `span_minutes` | 最旧成员到最新成员的 `started_at` 分钟数；单趟 `0.0`，空 run 为 `null` |
| `threshold_minutes` | 生效阈值（`NHMS_SCHEDULER_STALL_ROOT_BLOCKED_MINUTES`） |
| `newest_boundary` | 最新一趟的 `execution_boundary`；空 run 为 `null` |
| `remedy_verdict` | 按上表由 `newest_boundary` 得出的 verdict；空 run 为 `null` |
| `boundary_passes` | run 内每个边界各几趟（最多四个键），看得出 lane 是从哪个边界翻过来的 |

`remedy_verdict` 非空且 `span_minutes >= threshold_minutes` 即第 10 档、verdict 就是
`remedy_verdict`，只凭 receipt 就能复算。

receipt 顶层块 `root_blocked_run`（#2912 原样保留，每档 verdict 都写）只量 root 边界本身：

| 字段 | 含义 |
|---|---|
| `passes` | 从最新一趟起**恰为** `scheduler_root_preflight_blocked` 的连续趟数；任何别的边界都截断它 |
| `span_minutes` | 最旧成员到最新成员的 `started_at` 分钟数；单趟 `0.0`，空 run 为 `null` |
| `threshold_minutes` | 生效阈值（同上） |
| `newest_is_root_blocked` | 最新一趟是否 root-blocked |

它是 `preflight_blocked_run` 的前缀，所以 `newest_is_root_blocked` 为真且
`span_minutes >= threshold_minutes` 时本档必报（充分条件，与 #2912 时一样）；但本档也可能在
它不够阈值时报 —— 例如 lane 先在 `/ghdc` 上卡了一小时、再翻回 root —— 那时以
`preflight_blocked_run` 为准。

两个块的 `passes` / `span_minutes` 都只在 ordering-safe 前缀（`SCAN_LIMIT - 12` 趟；默认 `SCAN_LIMIT` = 96 时为 84
趟，按 5 分钟最小间隔算至少 415 分钟；实测 6.1 分钟/趟时约 505 分钟）里量，是故障时长的**下限**，不是故障时长本身。

处置：打开最新一趟产物，读 `root_preflight.blockers[]` 看是哪个 root 不可用；然后在
计算控制主机上逐个检查 `NHMS_SCHEDULER_ALLOWED_ROOTS` 的每一项，以及
`NHMS_SCHEDULER_REGISTRY_MANIFEST` 指向的 registry manifest 与其中登记的每个根目录：
**是否存在、是否已挂载**（`findmnt -T <path>`、`ls -ld <path>`；NFS `/ghdc/data/nwm/`
掉挂是首要嫌疑）。恢复挂载或修正配置后，按
[`../node22-control-plane-manual-recovery.md`](../node22-control-plane-manual-recovery.md)
的人工流程确认调度器下一趟不再被拒。修好 root 后 verdict 若换成本节下面三档之一，那是
同一次停摆的下一层阻塞（run 不清零），转对应一节；verdict 回到 `ok` 且
`preflight_blocked_run.passes == 0` 才说明最新一趟已经走过了全部 pre-candidate preflight。
**探针自己不修任何东西**。

##### stall-scheduler-db-free-runtime-blocked

**10b. `scheduler_db_free_runtime_blocked`** —— 第 10 档的 `preflight_blocked_run` 跨度
≥ `NHMS_SCHEDULER_STALL_ROOT_BLOCKED_MINUTES`，且最新一趟的 `execution_boundary` 为
`db_free_runtime_preflight_blocked`：root preflight 已过，但 DB-free 运行期 preflight 在
拿锁之前拒绝了本趟。它查的是 root preflight **不查**的那批路径与配置 ——
`NHMS_SCHEDULER_REGISTRY_MANIFEST` / `NHMS_SCHEDULER_CANONICAL_READINESS_INDEX` /
`NHMS_SCHEDULER_JOURNAL_ROOT` / `NHMS_SCHEDULER_STATE_INDEX` /
`NHMS_OBJECT_STORE_COPYBACK_ROOT` / `NHMS_SCHEDULER_NFS_RAW_MANIFEST_ROOT`（计算主机上多在
`/ghdc/...`，而 root preflight 查的根在 `/scratch/...`），外加 `DATABASE_URL` 必须为空、
Slurm 提交属主与 selector 配置。典型路径：`/ghdc` NFS 未挂载时先修好了 `/scratch` 的根，
lane 从 `scheduler_root_preflight_blocked` 翻到本边界，run 不清零、本档立即接替
`scheduler_root_blocked`（`preflight_blocked_run.boundary_passes` 里两种边界都在）。

处置（计算控制主机）：打开最新一趟产物，读 `db_free_runtime.blockers[]`（每条有 `code` / `field` /
`reason`）：

- `db_free_required_path_*`（`not_found`、`parent_missing`、`unsafe` 等）：对 `field` 指向
  的路径做 `findmnt -T <path>`、`ls -ld <path>`；`/ghdc/data/nwm/` 掉挂是首要嫌疑，恢复挂载；
  路径本身配错则改 `infra/env/compute.scheduler-dbfree.env`（权威行见 `infra/env/README.md`）。
- `database_url_forbidden`：DB-free 调度器的环境里混进了 `DATABASE_URL`，从 env 文件 /
  drop-in 里删掉。
- `accepted_submit_owner_missing`：补齐 `NHMS_SCHEDULER_RECONCILE_SLURM_USER` /
  `NHMS_SCHEDULER_RECONCILE_SLURM_ACCOUNT`。

修复后按
[`../node22-control-plane-manual-recovery.md`](../node22-control-plane-manual-recovery.md)
确认下一趟不再被拒。**探针自己不修任何东西**。

##### stall-scheduler-rollback-fenced

**10c. `scheduler_rollback_fenced`** —— 第 10 档的 `preflight_blocked_run` 跨度
≥ `NHMS_SCHEDULER_STALL_ROOT_BLOCKED_MINUTES`，且最新一趟的 `execution_boundary` 为
`scheduler_rollback_fence_prepared`：调度器拿到了锁，但文件 journal 上有一道 live 的
rollback fence（或 fence 读不出），本趟在挑候选前拒绝提交。

fence 是 `prepare-file-journal-rollback` **有意**写下的暂停，但 runbook 规定 fence 存在
期间调度器 timer/service 必须**停着**、前滚成功消费 fence 之后才恢复 timer
（[`service-bringup.md`](service-bringup.md) §3.1.3 的 rollback / roll-forward 段落）。timer 停着时
探针先报第 3 档 `timer_stopped`，所以**本档只在 timer 已恢复而 fence 仍在时出现**：要么
前滚还没做就恢复了 timer，要么前滚失败、fence 没被消费。不是可以静默的预期状态。

处置（计算控制主机）：打开最新一趟产物，读 `rollback_fence.reason` 与 `rollback_fence.receipt_id`。

- `file_journal_rollback_fence_prepared`：先确认没有 `node22-run-cycle-once.sh` 在跑（`pgrep -u "$(id -u)" -f '^(/[^ ]*/)?bash( -[^ ]+)* [^ ]*node22-run-cycle-once\.sh( |$)'` 为空），
  且 state-index 自动剪枝没在跑（`systemctl --user is-active nhms-scheduler-state-index-prune.service` 必须是 `inactive` 或 `failed`），再停 `nhms-compute-scheduler.timer`，确认旧 writer
  已停，再用 `receipt_id` 按上面两份 runbook 执行 `complete-file-journal-rollforward`；成功
  receipt 落盘、fence 被消费后再恢复 timer。
- `file_journal_rollback_fence_invalid`：fence / preparation receipt 校验失败或读不出，
  **不得**手工删 marker / receipt；停 timer，按同一 runbook 的 `preparing` / binding 篡改段落
  处置。

**探针自己不修任何东西**。

##### stall-scheduler-registry-blocked

**10d. `scheduler_registry_blocked`** —— 第 10 档的 `preflight_blocked_run` 跨度
≥ `NHMS_SCHEDULER_STALL_ROOT_BLOCKED_MINUTES`，且最新一趟的 `execution_boundary` 为
`db_free_registry_blocked`：调度器拿到锁、完成了 restart reconcile 与模型发现，但 file
provider 的 registry 证据是 `blocked`，本趟在挑候选前退出。progress guard 此时已构造
却**没写进产物**，所以这趟同样中性。

已有实例：2026-08-28 起 file-provider refresh timer 静默 inactive，11 天后 manifest 越过
168 小时 consumer 上限，compute 先 `file_manifest_stale`、随即停在本边界
（[`file-provider-refresh.md`](file-provider-refresh.md)）。

处置（计算控制主机）：打开最新一趟产物，读 `model_discovery.registry`（`status: blocked` 及其 reason，
例如 `file_manifest_stale`）。先查 file-provider refresh lane：
`systemctl --user list-timers nhms-scheduler-file-provider-refresh.timer --all` 与 refresh
timer 健康探针的 receipt，按 [`file-provider-refresh.md`](file-provider-refresh.md) 恢复
refresh；registry manifest 所在的 `/ghdc` 路径掉挂时按 10b 的挂载检查处置。refresh 产出新
manifest 后确认下一趟不再停在本边界。**探针自己不修任何东西**。

##### stall-submission-stalled

**11. `submission_stalled`** —— 两个信号任一成立（receipt 里各自带观测值与阈值，
看哪一对越界就知道是谁报的）：

- **计数**：连续 ≥ `NHMS_SCHEDULER_STALL_NO_SUBMISSION_PASSES`（默认 20）趟
  「零提交且有阻塞候选」；
- **时间闸门**（#2662）：自上一趟 progress 以来的每一趟非中性 pass 都是 blocked 或
  `in_flight_held`，且这段 run 的跨度 ≥ `NHMS_SCHEDULER_STALL_IN_FLIGHT_MINUTES`
  （默认 360 分钟）。

五类口径（每趟终态产物恰好落一类）：

| 类 | 判据 | 对计数 streak 的作用 | 对时间闸门 run 的作用 |
|---|---|---|---|
| progress | `counts.submitted_count > 0` | **打断** | **终止**，run 从这趟的 `started_at` 起算 |
| blocked | `submitted_count == 0` 且 `blocked_candidate_count > 0` | **延长** | **计入** |
| in_flight_held | 两个 count 都是 0，且 `skipped_candidates` 里至少一行 `status` 不是 `excluded`、同时 `reason` 不在调度器的终态 skip 集合内 | **跳过**（不延长、**不打断**） | **计入** |
| idle | 两个 count 都是 0，且没有任何在飞的 skip | **打断**（阻塞候选消失即阻塞已解除） | **终止**，run 从它之后最老的一趟起算 |
| neutral | 产物**无 `progress_guard` 键**，**或** 两个 count 任一缺失，**或** `status == "resource_limit_blocked"` | **跳过**（既不延长也不打断） | **跳过** |

`in_flight_held` 是 #2662 从 idle 里拆出来的。#2655 冻结期间每趟 96 个候选里 94 个被
skip 成 `active_duplicate_pipeline`、0 提交、0 阻塞，旧口径把它们全读成 idle，340 趟
零提交逐趟把 streak 清零，探针报了三十多小时 `ok`。skip 掉一个**还在飞**的候选不等于
阻塞解除。终态 skip 集合是调度器自己判断 frontier 能否越过一个 skip 的那个集合
（`scheduler_runtime._RETENTION_TERMINAL_SKIP_REASONS`：`completed_duplicate_pipeline` /
`terminal_hydro_success` / `terminal_completed_cycle` / `terminal_pipeline_success` /
`duplicate_candidate_identity`）；探针是 stdlib-only，带的是字面量拷贝，由 parity 用例
钉死；改 `scheduler_runtime.py` 的 PR 跑全量 pytest 时一并执行。
判定与调度器同向 fail-safe（**未知即在飞**）：集合外的任何 reason（含以后新增的）、
没有 `reason` 的行、不是对象的行、`skipped_candidates` 不是列表、
`skipped_candidate_count > 0` 而列表缺失或行数少于 count，全部算在飞；
一行 skip 都没有（无列表且 count 为 0）仍是 idle。
唯一的例外是 **`status == "excluded"` 的行不算在飞，不看 `reason`**：调度器把永久排除
也写进 `skipped_candidates`，例如 recalibration cutover 之后每趟都带的
`lineage_scoped_out_pre_cutover`（该模型在这个 cycle 还不存在，#1735），它不在终态
集合里，但背后没有任何东西在跑。只看 reason 的话 cutover 后回看窗口内每趟零提交都被读成
`in_flight_held`，健康 lane 过了 360 分钟就误报本档。`status` 与 `reason` 在 writer 的
summary 档都会保留；非 `excluded` 行上的未知 reason 仍按在飞处理。

时间闸门的量法：

- 跨度 = run 里**最新一趟**的 `started_at` − run 的起点，**不量到时钟**。量到时钟的话
  一趟实测 193 分钟的健康长 pass 在飞期间会凭空把跨度推过闸门；产物断流是第 7 档的事。
- 起点：上一趟 progress 还在扫描前缀内时取它的 `started_at`（`in_flight_run_ended_by:
  "progress_pass"`）；被一趟 idle 截断时取 run 里最老一趟（`"idle_pass"`）；前缀走完
  还没见到 progress / idle 时也取 run 里最老一趟（`"scan_window"`），此时
  `in_flight_run_start_is_lower_bound: true` —— 上一趟 progress 已经在扫描窗口之外，
  真实时长**不短于**这个数。#2655 冻结末期就是这个形状。
- 健康的在飞 forecast 不会触发：`active_duplicate_pipeline` 低于闸门时仍是 `ok`。

receipt 字段（足够独立重推）：`passes.in_flight_held_count`；
`signals.in_flight_run_passes` / `in_flight_run_in_flight_held_passes` /
`in_flight_run_started_at` / `in_flight_run_newest_started_at` / `in_flight_run_ended_by` /
`in_flight_run_start_is_lower_bound` / `in_flight_run_span_minutes` 对 `in_flight_minutes`。

中性**不是 status 允许表**。调度器自己的口径是「early-exit / pre-lock /
lock-contended / resource-limit-aborted」**四类早退写入点**，不是四个 status 字符
串；`progress_guard` 在 `scheduler_runtime.py:834` 才构造，早退 pass 的产物里没有
该键 —— 那才是这四类的可观测投影。实测 276 份完全吻合。
反例（写进用例钉死）：`scheduler_2026092223_7e6955b406ba.json` 是
`restart_reconciled` 且 `blocked_candidate_count=47`，正是 #2570 四趟停摆的第一趟，
按词表会被当中性跳过；`preflight_blocked` 是 fully-observed、调度器自己会计数。
第三条（`resource_limit_blocked`）不是退回词表，而是同一写入方的第二种形状：
resource-limit 路径写 `counts` 两个键都为 0，且 `error.details` 带 guard 时会附上
`progress_guard`，前两条漏掉它就会落进 idle 去**打断** streak。

streak 与时间闸门 run 的遍历范围都是**排序余量担保的前缀** `SCAN_LIMIT - 12`（默认 84 趟），**不是**
阈值本身：中性趟被跳过但在任何按位置切的窗口里仍占一个名额，窗口若等于阈值 20，
里面只要有一趟中性（实测约 1/16 趟），streak 上限就是 19、这档永远不报。
receipt 的 `evidence.streak_window` 记这个前缀长度，
`signals.no_submission_neutral_skipped` 记本次遍历跳过的中性趟数。
失败信里 verdict 行之前的 `stuck` 行已经点出卡住的 cycle 与 reason（格式与边界见 6.2.6；本档从
`consecutive_passes >= 1` 起列，比 receipt 的 `open[]` 宽）。
处置（计算控制主机）：读 receipt 的 `passes` 计数与最新几趟产物的 `blocked_candidates`，转
[`../scheduler-dbfree-typed-reasons.md`](../scheduler-dbfree-typed-reasons.md)。
时间闸门报的（`in_flight_run_span_minutes >= in_flight_minutes` 而计数 streak 不够）
改读最新几趟产物的 `skipped_candidates[].reason`：全是 `active_duplicate_pipeline` 说明
有 pipeline 六小时没走完，先 `squeue` / `sacct` 核对对应作业是否真的在跑；held 的
forcing / forecast reservation 走
[`../failed-basin-retry.md`](../failed-basin-retry.md) 的有保护运维动作。

##### stall-no-progress-circuit-open

**12. `no_progress_circuit_open`** —— `no-progress-tracker.json` 里存在**未被抑制
的**条目 `consecutive_passes >= NHMS_SCHEDULER_STALL_CIRCUIT_PASSES`（默认 20）。
该阈值**刻意高于**调度器自身的 observe 阈值
`NHMS_SCHEDULER_NO_PROGRESS_CIRCUIT_PASSES=3`：circuit 负责观测，探针负责告警，
两者解耦。抑制见 6.2.4；**抑制管不到 frontier 上的作业类条目**（#2662；候选类条目不享受这条
豁免，见 6.2.4）：`open[]` 里
`suppression_bypassed_frontier: true` 的行，其 reason 在白名单内，但它的 cycle 正是
调度器当前在做的那个。
失败信里 verdict 行之前的 `stuck` 行列的正是触发本档的那些条目，按 cycle 与 reason 归组（6.2.6）。
处置：按 §6.1 的 reason 三类表定位下游 runbook。

##### stall-ok

**13. `ok`** —— 以上皆不匹配。仅在无任何条件匹配时可达。

#### 6.2.2 阈值 retune（drop-in，不是 EnvironmentFile）

service unit **刻意不带 `EnvironmentFile`**：shipped 默认值就是计算角色的生产值，
env 文件会多出一个能静默放宽告警阈值的未跟踪面。改阈值一律走 drop-in：

```bash
# 计算控制主机，生产用户
mkdir -p ~/.config/systemd/user/nhms-node22-scheduler-stall-health.service.d
cat > ~/.config/systemd/user/nhms-node22-scheduler-stall-health.service.d/10-thresholds.conf <<'EOF'
[Service]
Environment=NHMS_SCHEDULER_STALL_MAX_PASS_AGE_MINUTES=480
EOF
systemctl --user daemon-reload
```

**只用 `daemon-reload`，不要 `daemon-reexec`**：reexec 会重启托管生产调度器的
user manager，而第 5 档正把「user-systemd 被重新执行过」列为
`scheduler_not_triggering` 的疑似成因 —— 调阈值的步骤不能成为它所调告警的成因。

`NHMS_SCHEDULER_STALL_SUPPRESSED_REASONS` 区分「未设置」与「显式置空」：
drop-in 写 `Environment=NHMS_SCHEDULER_STALL_SUPPRESSED_REASONS=`（等号后为空）即
**清空**抑制白名单，不会被还原成 checked-in 默认值；删掉该行才是回到默认。

范围校验（越界即退出码 2，判级前拒绝）：两个 age ≥ 240；
`LIMIT_LOOKBACK_MINUTES` ≥ 30（须覆盖探针周期 15 + `RandomizedDelaySec=60` +
余量）；`LOCK_PASSES` / `NO_SUBMISSION_PASSES` ≥ 2；`CIRCUIT_PASSES` ≥ 1；
`SCAN_LIMIT > max(NO_SUBMISSION_PASSES, LOCK_PASSES) + 12`（**严格大于**；12 是单小时桶
余量，实测单桶最多 8 趟）；`MAX_ENTRIES_SCANNED >= SCAN_LIMIT`；
`10 <= IN_FLIGHT_MINUTES <= (SCAN_LIMIT - 12 - 1) * 5`（默认 `SCAN_LIMIT=96` 时上限 415）；
`10 <= ROOT_BLOCKED_MINUTES <= (SCAN_LIMIT - 12 - 1) * 5`（#2912，默认 60；同一前缀、
同一可达上限，校验排在 `IN_FLIGHT_MINUTES` 之后）。
严格大于是因为 streak 只在前缀 `SCAN_LIMIT - 12` 里找：前缀必须比阈值长，否则前缀里
一趟中性就把 streak 封顶在阈值减一、这档永远不报。**调高任一 streak 阈值时同步调高
`SCAN_LIMIT`**：例如 `NO_SUBMISSION_PASSES=84` 需要 `SCAN_LIMIT >= 97`，只改前者而留着
默认 96 会被拒绝（退出码 2）。

`NHMS_SCHEDULER_STALL_IN_FLIGHT_MINUTES`（#2662，默认 360）的标定与上下界：

- **下侧（健康 lane 不误报）**：run 从 progress 那趟的 `started_at` 起算，所以跨度里含
  那趟 pass 自己的时长 —— 实测相邻 `started_at` 间隔最大 193.9 分钟（p99 160.4）——
  再加它提交的 forecast，#1736 实测 65–79 分钟。两个最大值叠加 273 分钟是仓库里记录
  过的最长健康 run；360 约为其 1.3 倍，并与两个 age 阈值同值。
- **上侧（闸门必须够得着）**：上一趟 progress 滑出扫描窗口后，跨度只能在读到的前缀里
  量，上限是 `前缀 - 1` 个 pass 间隔。调度器 timer 是 `OnUnitActiveSec=5min`，两趟最密
  相隔 5 分钟，所以配置校验拒绝 `IN_FLIGHT_MINUTES > (SCAN_LIMIT - 13) * 5`：比这更大
  的闸门没有任何可读证据能满足，等于一个永远不报的 verdict。这也是 `SCAN_LIMIT` 默认从
  64 抬到 96 的原因：`(64 - 13) * 5 = 255 < 360`，`(96 - 13) * 5 = 415`。#2655 冻结
  实测 6.1 分钟一趟，84 趟前缀跨 505 分钟。
- **升级注意**：已有 drop-in 把 `SCAN_LIMIT` 钉在低于 85（含旧默认 64）而没同时调低
  `IN_FLIGHT_MINUTES` 的，升级后探针每个 tick 退出码 2。删掉该行或抬到 ≥ 85；
  调高闸门时按 `SCAN_LIMIT >= IN_FLIGHT_MINUTES / 5 + 13` 同步调高扫描量。
- 调低闸门前先看 `in_flight_run_span_minutes` 的历史分布：低于 273 就会在实测出现过的
  健康形状上误报。
**改完必须把 drop-in 记在本节** —— 一个没人看得见的阈值就是没人能审计的阈值。

#### 6.2.3 安装步骤与装前装后对拍

**本单不发安装脚本**。`scripts/install_node22_refresh_timer_health.sh` 的
protected-state 是**强制执行 + 自动回滚**（`ERR` trap 失败即移除探针单元、两段式
install/enable、机器可读 `protected_unchanged`，保护集是
`nhms-compute-scheduler.{timer,service}` +
`nhms-scheduler-file-provider-refresh.{timer,service}` **四个**单元）。
下面这套人工对拍**明确放弃**三样东西，不声称等价：**强制性**（没人拦着你手滑）、
**自动回滚**（出错不会自己收拾）、以及 **`nhms-scheduler-file-provider-refresh`
那对单元的保护**（本流程只对拍调度器那两个）。补 installer 是独立一单。

```bash
# 计算控制主机，生产用户；三步都在这台主机上跑：四份快照写在这台主机的 /tmp 下，第 3 步的 diff 也在这里比对
# 1) 装前快照（必须留档）：对拍集只含 Id,UnitFileState；运行态另存、不参与 diff
systemctl --user show nhms-compute-scheduler.timer nhms-compute-scheduler.service \
  -p Id,UnitFileState | tee /tmp/sched-before.txt
systemctl --user show nhms-compute-scheduler.timer nhms-compute-scheduler.service \
  -p Id,ActiveState,SubState | tee /tmp/sched-before-runtime.txt

# 2) 安装（只拷贝探针自己的两个文件，绝不碰调度器单元）
install -m 0644 /scratch/frd_muziyao/NWM/infra/systemd/nhms-node22-scheduler-stall-health.service \
    ~/.config/systemd/user/ &&
  install -m 0644 /scratch/frd_muziyao/NWM/infra/systemd/nhms-node22-scheduler-stall-health.timer \
    ~/.config/systemd/user/ &&
  systemctl --user daemon-reload &&
  systemctl --user enable --now nhms-node22-scheduler-stall-health.timer

# 3) 装后快照并对拍：Id,UnitFileState 必须逐行一致（机器可判）
systemctl --user show nhms-compute-scheduler.timer nhms-compute-scheduler.service \
  -p Id,UnitFileState | tee /tmp/sched-after.txt
systemctl --user show nhms-compute-scheduler.timer nhms-compute-scheduler.service \
  -p Id,ActiveState,SubState | tee /tmp/sched-after-runtime.txt
test -s /tmp/sched-before.txt && test -s /tmp/sched-after.txt &&
  diff /tmp/sched-before.txt /tmp/sched-after.txt && echo PROTECTED_UNCHANGED
```

两份快照都必须非空：`tee` 让管道的退出码取它自己的，`systemctl --user show` 失败（例如没有 user bus）
时两份快照都是空文件，空对空的 `diff` 不能算"保护集未变"，所以先 `test -s`。

`PROTECTED_UNCHANGED` 只对 `Id,UnitFileState` 判定：`ActiveState`/`SubState` 会随
一趟 pass 起落而变（在飞时 service 是 `activating`），含进 diff 就无法机器判定。
两份 `*-runtime.txt` 单独留档，作为装机时刻的运行态记录，不参与通过/失败判定。
`UnitFileState` 任何变化都是事故，立即回滚探针单元。

#### 6.2.4 抑制白名单：当前值与出处

`NHMS_SCHEDULER_STALL_SUPPRESSED_REASONS` 默认值（checked-in）：

```
ambiguous_fallback_match:comment_accounting_unproven
```

**为什么这条不能自动收敛**：该 reason 由
`services.orchestrator.reconcile_reserved.reconcile_reserved_unbound_jobs` 写出 —— 当 name-window fallback 匹配到
两个及以上 owned in-window master 时，控制器无法证明 forcing identity
（`services.orchestrator.reconcile_sacct_probe._query_forcing_controller_identity`），durable reason 落为 `comment_accounting_unproven`。
根因是**本 Slurm 集群不存 `job_comment`**（#1116；2026-11-27 在 `w3` 上核对，`AccountingStoreFlags = (null)`，
见 [receipt](../receipts/2026-11-27-w3-pgrep-and-slurm-accounting-flags.md)），exact-comment 对账因此
unproven；出处见 [`../failed-basin-retry.md`](../failed-basin-retry.md) `:343-350`
（该 durable outcome 类「没有自动出口」，held 行保持 `reserved`、之后每趟都失败直到被处置）
与 `:459-477`（fallback 失败的 outcome 表中 `ambiguous_fallback_match` /
`match_count=2` 一行，以及「fallback 失败从不进入 release ladder、从不产生自动
absence/release 出口」，处置是有保护的 `nhms-pipeline demote-reserved-job` CAS）。
本 session（#2570，2026-09-23 记录）在 node-22 实测 reconcile `match_count 2` 无法自行收敛。tracker 里这两条的
`consecutive_passes` 实测已到 1300 / 1198，裸阈值会让告警永久钉住 → 告警疲劳 →
运维被训练成忽略它。**不能自动收敛不等于可以无视**：处置走上述有保护的运维动作。
追踪见 #2570（计算角色一侧）与 #1116（根因侧）。

纪律：

- **配置**匹配的是 **reason 精确串**，不是前缀、不是 `subject_id`（后者带 cycle，
  每个新 cycle 都要改配置，必然腐烂）。
- **抑制只对 lane 已经甩在身后的条目生效，管不到 frontier**（#2662）。frontier = 最新
  一趟**非中性** pass（lock-contended / resource-limit 的中性趟没有候选列表，取它会让
  bypass 一闪一闪）在 `candidates` / `blocked_candidates` / `skipped_candidates` 里出现
  过的全部 `(source, cycle_time)`。也就是说 frontier 是那一趟的**每一个** cycle ——
  整个 discovery 窗口，而不只是最新的那个 cycle。条目 `subject_id` 里的 `<source>_<YYYYMMDDHH>`
  （例：`job_cycle_ifs_2026092500_...`）等于其中之一即在 frontier 上：**source 一并
  比较**（同 cycle 的另一个 source 不算）、**大小写不敏感**（`subject_id` 里是 `ifs`，
  候选行里是配置的 `IFS`），且必须夹在下划线之间。这样的条目**按未抑制判级**，进
  `open[]` 并带 `suppression_bypassed_frontier: true`，`signals.
  circuit_bypassed_frontier_entries` 是条数；receipt 的 `frontier.pass` /
  `frontier.cycles` 记着本次比对用的那趟产物和它的 cycle 集合。这一步由探针从产物里
  推导，**不需要改配置**。出处：#2655 冻结时 tracker 里四条同 reason 的条目，两条是老
  cycle 的慢性噪声（2200 / 2098 趟），两条正是冻结本身（338 趟），被同一条规则一起
  压掉。
- **frontier 豁免只认作业类条目，候选类条目不在其列**（#3596）。候选类条目的 `subject_id` 是
  `<source>:<UTC 时间>:<model>:<scenario>`（例：`gfs:2026-09-25T00:00:00Z:<model>:<scenario>`），
  里面没有 `<source>_<YYYYMMDDHH>` 这种写法，所以**永远不算在 frontier 上**：它的 reason 只要在
  抑制名单里，就一直留在 `suppressed[]`，不管是哪个 cycle。这是有意的——候选类条目几乎只在该候选
  于当前这趟 pass 里被阻塞时才存在，若也按 frontier 豁免，对候选类 reason 的抑制就形同虚设。
  后果要清楚：把某个 `blocked:*` reason 写进 `NHMS_SCHEDULER_STALL_SUPPRESSED_REASONS`，这些候选
  就不再触发 verdict 12，**包括正在做的那个 cycle 的候选**。verdict 11（`submission_stalled`）不受
  抑制影响，但它只在整条 lane 按趟数或时间阈值都没有任何提交时才触发；lane 还在提交别的 cycle 的
  作业时，被抑制的那批候选**两个 verdict 都不会报**。默认名单只含一个作业类 reason；要加
  `blocked:*` 之前先确认这正是想要的静默。
- **抑制只作用于 verdict 12**，对 verdict 1–11 任何一条都没有影响。
- 被抑制的条目照样写进 receipt 的 `suppressed[]`
  （`subject_kind`/`subject_id`/`reason`/`consecutive_passes`/`matched_rule`），
  可审计性由 receipt 承担，不靠人记。
- `suppressed[]` 里的条目**应走人工处置流程**（上面 `failed-basin-retry.md` 的有保护
  运维动作），**不是可以无视**：抑制只是不让它每 15 分钟重复告警，不是宣布它无害。
- 残余风险（明写、不消除），#2662 之后收窄为三条：
  1. 复用被抑制 reason、且 cycle **不在** frontier 上的真实新 stall，verdict 12 不报
     （例如调度器已经越过去的老 cycle 上新挂住的 held 行）。接受，因为该 reason 已判定
     为不能自动收敛、且按上条走人工处置。
  2. frontier 那趟产物的候选行读不出 `source` / `cycle_time` 时 `frontier.cycles` 为空，
     本 tick 没有条目能被 bypass（receipt 里 `frontier.pass` 有名而 `cycles` 为 `[]`）。
     writer 尺寸回退把候选列表清空的那种产物 `status` 是 `resource_limit_blocked`，属
     中性、不会被取作 frontier；前缀里若**全是**中性趟，frontier 与时间闸门的 run 都
     为空，这两条规则都不报，由第 8 档 `pass_limit_blocked` 覆盖（前缀全是
     guard-less preflight-blocked 趟时由第 10 档（`scheduler_root_blocked` 与 10b–10d）覆盖）。
  3. `subject_id` 不带 `<source>_<YYYYMMDDHH>` 的条目（candidate 类
     `gfs:2026-09-23T00:00:00Z:<model>:<scenario>`）永远不匹配 frontier，继续被抑制
     （有意如此，见上面「frontier 豁免只认作业类条目」一条，#3596）。

  换 reason 类的 stall 仍会报；frontier 整体不动的冻结由 verdict 11 的时间闸门独立
  覆盖，不依赖 tracker。

#### 6.2.5 巡检行：探针自己还活着吗

`Persistent=` **不能**复活一个「enabled 但 inactive」的探针 —— 那种 timer 永远
不会跃迁到 active，也就没有任何时刻去重放漏掉的 tick。所以探针自身的存活是**人工
巡检项**：

```bash
# 计算控制主机，生产用户
systemctl --user list-timers nhms-node22-scheduler-stall-health.timer --all &&
  cat /scratch/frd_muziyao/nhms-prod/workspace/scheduler-stall-health/receipts/latest.json
```

两条判据：

1. `list-timers` 的 **NEXT 不是 `-`**（探针 timer 用的是 `OnCalendar`，与被监视的
   `OnUnitActiveSec` 调度器 timer 不同，它**有** realtime next elapse）。
2. receipt 的 `generated_at` 新鲜 —— 15 分钟周期 + `RandomizedDelaySec=60`，
   超过 20 分钟没更新就是探针自己停了。

receipt 里每个信号的**观测值与其阈值并列**（`last_trigger_age_minutes` 对
`max_trigger_age_minutes`，`no_submission_streak` 对 `no_submission_passes`，
依此类推），所以判级可以只凭 receipt 独立重推，不需要回到证据根。

#### 6.2.6 失败信里的 `stuck` 行：卡住的是哪个 cycle（#3574）

第 11、12 档（`submission_stalled` / `no_progress_circuit_open`）报出时，探针在 verdict 行**之前**
往 stderr 多打几行，随失败信的 30 行 journal 一起寄出，不用登计算控制主机就能看到卡住的 cycle：

```text
node22-scheduler-stall-health: stuck cycle=gfs_2026052106 reason=blocked:permanent_failure_guard subjects=132 passes=20..24 e.g. <model>, <model>, <model>
node22-scheduler-stall-health: verdict=no_progress_circuit_open exit_code=1 …
```

- **一行一组**，组 = （cycle，reason）。`subjects` 是组内 tracker 条目数，`passes` 是它们
  `consecutive_passes` 的最小..最大（相等也写成 `20..20`），`e.g.` 后面是组内最小的至多三个不同样例。
- **cycle 从 subject id 的形状读**，不看 `subject_kind`：
  - 候选形（`<source>:<UTC 时刻，Z 或 +00:00 结尾>:<model>:…`）→ `<source 小写>_<YYYYMMDDHH>`，样例是 model；
  - 作业形（id 里第一处「一段不含下划线的名字 + `_` + 恰好十位数字」，如
    `job_cycle_ifs_2026091100_convert_…`）→ `<名字小写>_<十位数字>`，样例是整个 id。source 名带下划线时
    只取最后一段（`…_ecmwf_aifs_2026092412_…` 标成 `aifs_2026092412`；生产的 `gfs` / `ifs` 没有这个问题）；
  - 都不是 → `cycle=unknown`，样例是整个 id。
- **列哪些条目**：与判级同一套划分（同一份抑制白名单、同一条 frontier 豁免，6.2.4）。
  - 第 12 档：`consecutive_passes` 达到 circuit 阈值的未抑制条目，即触发本档的那些；
  - 第 11 档：阈值取 1，即**所有**未抑制条目 —— 这一档靠趟数或时间闸门报，报的时候可能还没有条目
    攒到 circuit 阈值。刚在最新一趟第一次被阻塞的条目也会列出，靠 `passes=` 区分；restart reconcile
    没做完期间被冻结的作业类条目也可能在列。
  - 所以第 11 档下 `stuck` 行与 receipt 的 `open[]` **不是同一个集合**：`open[]` 用 circuit 阈值，
    且截到 20 行（`open_truncated`）。
  - 被抑制的候选类条目不列（frontier 豁免只认作业类，6.2.4）。
- **顺序与上限**：按 cycle 的十位数字升序（最早的 cycle 正是 backfill 在等的那个），再按名字、reason；
  `unknown` 排最后。至多六行组；多出来的合成一行
  `stuck not listed: groups=<n> subjects=<m>`。
- **tracker 里没有可列的条目**（没有 tracker、空、或全被抑制）而 frontier 有 cycle 时，只打一行
  `stuck frontier_cycles=<key>,<key>,…`（至多六个，余下记 `,+<n>`）。候选每趟都被重新派发、从未
  blocked 的停摆（#3574 归因修复之前的形状）只会得到这一行。两者都没有就什么都不加。
- **文本安全**：id 与 reason 来自文件。可打印 ASCII（`0x21`–`0x7E`）之外的每个字符换成 `?`
  （空格也换，所以带空格的 reason 里会出现 `?`）；cycle、reason、每个样例截到 64 字符；整行不超过
  256 字符，放不下的样例整个省略、不截半个。subject id 伪造不出一行 verdict。
- 别的档（含 `ok`）stderr 不变；receipt、`--json` 的 stdout、退出码在所有档都不变。verdict 行仍是
  探针的最后一行（receipt 写失败时其后还有原有的那一行）。
- 信里没有 `cohort_run_id`：要放行的 run 仍从 `blocked_candidates[].state_evidence.cohort_run_id` 读
  （[`../failed-basin-retry.md`](../failed-basin-retry.md) 的 #3574 条目）。
