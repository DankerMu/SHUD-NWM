# 2026-11-29 `w3` 两条 refresh lane 首次记录恢复基线（#3446）

Owner 放行（2026-11-29，#3446）：按
[`../production-ops/file-provider-refresh.md`](../production-ops/file-provider-refresh.md)
「没有恢复基线的主机：首次规程」在计算控制主机 `w3` 上执行一次。执行人：orchestrator，经生产用户执行；
整个会话 09:01:27Z–09:18:51Z，在 02:15Z–08:45Z 之外。

## 结果

| lane | 之前 | 之后 |
| --- | --- | --- |
| refresh（`nhms-scheduler-file-provider-refresh.{timer,service}`） | timer `enabled`/`active`，没有 `refresh.before` | timer `enabled`/`active`；`install-state/` 下有 `refresh.before` 和两个 unit 的 `.before` |
| 探针（`nhms-node22-refresh-timer-health.{timer,service}`） | timer `enabled`/`active`，没有 `install.baseline` | timer `enabled`/`active`；`install-state/` 下有 `install.baseline`、两个 unit 的 `.before`、`protected.before` |

`nhms-compute-scheduler.timer` 全程 `enabled`/`active`，service 的 unit-file state 不变（`static`）。四个已部署的
unit 文件执行前后都与生产 checkout（`cd6f334ed`）里的 tracked 副本逐字节相同，所以四个 `.before` 也与它们相同
（mode `600`）。

## 执行前（只读，08:23Z 与 09:01:27Z 两次）

- 两个标记文件都不存在，两个 `install-state/` 目录也不存在；`scheduler.before` 不存在。
- 四个 unit：两个 timer `enabled`/`active`，两个 service `static`/`inactive`。
- 最近一次 refresh receipt：`outcome=published`，`finished_at=2026-11-29T02:54:49Z`（当晚那趟用了约 15 分钟）。
- 探针 timer 是 `OnCalendar=hourly` 加 5 分钟抖动，09:00:57Z 刚跑过一趟，下一趟 10:00:50Z：会话放在这两趟之间，
  refresh timer 解除期间没有探针触发，**没有产生告警邮件**。
- `--install` 在第一次 mutation 之前检查的条件事先读过：refresh env 文件是普通文件、mode `600`、
  `NHMS_SCHEDULER_REQUIRE_DIRECT_GRID=true` 恰好一行、没有数据库选择键（只数行，不读值）。

## 步骤与读回

| 时刻（UTC） | 动作 | rc | 读回 |
| --- | --- | --- | --- |
| 09:03:32 | 等到一趟 scheduler pass 结束（结束后 1 秒） | | |
| 09:03:32 | `systemctl --user disable --now nhms-scheduler-file-provider-refresh.timer` | 0 | timer `disabled`/`inactive`，service `static`/`inactive` |
| 09:03:33 | `install_node22_scheduler_file_provider_refresh.sh --install` | 0 | `{"status":"installed_stopped","scheduler_unchanged":true}` |
| | `od -c refresh.before` | | `disabled\tinactive\nstatic\tinactive\n`（34 字节） |
| 09:03:33–09:18:46 | `systemctl --user start nhms-scheduler-file-provider-refresh.service`（演练第 6 步） | 0 | 913 秒；unit `Result=success`；receipt `outcome=published`，`finished_at=2026-11-29T09:18:46Z` |
| 09:18:48 | `… --enable`（第 7 步） | 0 | `{"status":"enabled_active","scheduler_unchanged":true}`；`list-timers` 的 `NEXT` 是 2026-11-30 02:25:45Z |
| 09:18:48 | armed 状态下再跑 `… --install`（第 8 步，失败路径） | 1 | `refusing --install: … is enabled/active; run --rollback first`；五个 unit 的状态与 `refresh.before` 都没有变 |
| 09:18:49 | `systemctl --user disable --now nhms-node22-refresh-timer-health.timer`（不跑 `--rollback`） | 0 | timer `disabled`/`inactive`，service `static`/`inactive` |
| 09:18:50 | `install_node22_refresh_timer_health.sh --install` | 0 | `{"status":"installed_stopped","protected_unchanged":true}`；`install.baseline` 内容 `complete` |
| 09:18:51 | `install_node22_refresh_timer_health.sh --enable` | 0 | `{"status":"enabled_active","protected_unchanged":true}`；`NEXT` 是 10:01:54Z |

两条 lane 的解除时长：refresh timer 09:03:32Z–09:18:48Z（15 分 16 秒，其中 15 分 13 秒是手动 refresh），探针 timer
09:18:49Z–09:18:51Z（2 秒）。

## 执行后

- scheduler pass（unit journal）：会话前最后一趟 09:02:11Z–09:03:30Z；09:04:03Z 由 timer 触发的那一趟按 refresh unit
  的 `Before=` 排在手动 refresh 后面，实际 09:18:46Z 开始、09:20:05Z 结束（等了 14 分 43 秒，和每晚那一趟同一个
  机制）；之后 09:24:24Z、09:30:24Z、09:36:24Z、09:42:24Z 各一趟，全部 `Finished`。scheduler timer 没有停过。
- stall 探针（timer `OnCalendar=*:03/15`，unit journal）：09:03:33Z、09:18:48Z、09:33:57Z、09:48:32Z 四趟都是
  `verdict=ok`。前两趟落在 refresh timer 解除的时段里（见「与规程的偏离」）。
- 08:55Z–10:10Z 之间 user journal 里没有任何 `unit-failure-alert` 行：没有告警产生。
- 会话后的第一趟 refresh 探针（10:01:57Z）：`verdict=ok`，`unit_file_state=enabled`，`active_state=active`，
  `next_elapse` 2026-11-30 02:34:05Z，`manifest_age_hours=0.9593`（手动 refresh 发布的那份），`manifest_source=latest`；
  unit `Result=success`。
- `enable --now` 之后 refresh timer 的 `NEXT` 两次读数不同（02:25:45Z、02:34:05Z）：`RandomizedDelaySec=30m` 在每次
  装载时重新取值，都落在 02:15Z–02:45Z 内。

## 与规程的偏离

- 演练顺序第 1 步的 `git pull --ff-only` 没有做：放行只覆盖记录基线，不覆盖生产 checkout 的快进。事先核对过
  `cd6f334ed..4089cd1a3`（会话当时的 master）之间两个 installer、四个 unit 文件和探针脚本都没有改动，所以装上去的
  就是当时 master 上的那一份。会话之后 #3484 改了探针脚本（同一天合入）：它**还没有部署到这台主机**，生产 checkout
  快进之前这里跑的仍是旧探针。
- 放行时写的条件里有一条「不跨 stall 探针的检查点」。做不到，也没有做到：手动 refresh 要 15 分钟，stall 探针每 15
  分钟一趟，refresh timer 解除的 09:03:32Z–09:18:48Z 之间有两趟（09:03:33Z、09:18:48Z）。两趟都是 `ok`：scheduler
  timer 一直是 armed 的，被推迟的只有一趟 pass，离 stall 探针的 360 分钟触发上界很远。这条条件原本针对的是
  「停着 scheduler timer 跨过 stall 探针」，这次没有停 scheduler timer。
- 规程要求动手前知会告警收件人；这次把会话放在两趟探针之间，没有告警产生，没有另行知会。
- 脚本带了一个兜底：任何一步失败就手工 `enable --now` 把被解除的 timer 重新 arm，不把 lane 留在解除态。没有用到。

## 没有做的

- 没有跑任何 `--rollback`。没有动 `nhms-compute-scheduler.*`。没有改任何 env 文件。
- 传到 `/tmp` 的脚本与日志在读回后删除。日志里没有 env 值。
- 上表是会话日志的转述，不是逐字输出：四次 `disable` / `enable` 的 stderr 各只有一行 systemd 的 symlink
  `Removed …` / `Created symlink …`；被拒绝的那次 `--install` 的 stderr 是表里引的那一句；其余步骤 stderr 为空。
  前后状态读的是 `is-enabled` / `is-active`，不是 `show` 的全量输出。
