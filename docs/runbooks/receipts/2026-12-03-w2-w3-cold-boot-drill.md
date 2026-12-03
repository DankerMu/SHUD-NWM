# w2 / w3 冷启动演练回执（#3359 条目 6）

- 日期：2026-12-03，14:33Z–14:49Z
- 范围：owner 2026-11-29 定的基本演练——先重启 w2，再重启 w3，各一次。**没有**做"w2 关机时启动 w3"那一轮。
- 授权：owner 2026-12-03 给出窗口。开始前确认的三点记在 #3359：带着待生效的新内核重启；没有控制台也做；接受可能的告警邮件。
- 操作方式：全程经 SSH。两次重启之间设闸门：w2 的检查全部通过并跑完一趟 scheduler pass 之后才动 w3。没有取消任何作业。

## 结果

两台主机都在约一分半钟内回到完整服务状态，不需要任何手工处理，没有发出告警邮件。

| | w2 | w3 |
|---|---|---|
| 发出重启 | 14:33:37Z | 14:40:40Z |
| SSH 不可达 → 可达 | 14:33:50Z → 14:35:30Z | 14:40:51Z → 14:42:12Z |
| `uptime -s` | 14:35:13Z | 14:42:01Z |
| 内核 | 6.8.0-71 → 6.8.0-151 | 6.8.0-71 → 6.8.0-151 |
| 上一次开机 | 2026-11-20T07:40Z | 2026-11-20T07:50Z |

两台重启前都有 `reboot-required`（待生效的内核和 libc6），所以这次同时是一次内核升级；重启后标记消失。6.8.0-71 仍在 GRUB 里。

## 时间线

| 时间 (UTC) | 事件 |
|---|---|
| 14:13–14:18 | 只读预检：队列空，两节点 `idle`，w3 3 处 / w2 5 处 nfs4 挂载，系统级文件校验 OK，w3 生产用户无失败单元。新内核的 initrd 和 nfs / nfsd 模块在，没有进行中的包事务。 |
| 14:33:33 | stall 探针（`*:03/15`，带 60 s 随机延迟）跑完，结果 `success`。 |
| 14:33:35 | pass 边界（无 pass、队列空）停 w3 的 scheduler 定时器；同时挂了一个 22 分钟后触发的兜底恢复（只在 runs 可读时恢复定时器）。 |
| 14:33:37 | 重启 w2。 |
| 14:35:13 | w2 启动。14:35:25 slurmd 起来；14:35:40 的检查全部通过。节点状态一直是 `idle`（停机约一分半钟，短于 `SlurmdTimeout=300`，slurmctld 没有把它标成 down）。 |
| 14:38:12 | 恢复 scheduler 定时器（共停 4 分 37 秒，落在两趟 stall 探针之间），撤掉兜底。定时器恢复即触发一趟 pass。 |
| 14:39:27 | w2 回来后的第一趟 pass 结束，`Result=success`。 |
| 14:40:33 | 每小时的 journal 备份成功（`LAST_OK`）。 |
| 14:40:39 | pass 边界停 scheduler 定时器（该定时器是 enabled，开机会自己起来，所以不挂兜底）。 |
| 14:40:40 | 重启 w3。 |
| 14:42:01 | w3 启动。14:42:10–14:42:11 munge、nfs-server、MariaDB、slurmdbd、slurmctld、slurmd 依次起来；生产用户的 user manager 因 linger 自动起来，gateway 14:42:11 启动（`NRestarts=0`）。 |
| 14:42:43–14:44:11 | w3 启动后的第一趟 pass，`Result=success`。 |
| 14:43:32 | `nhms-mounts-ensure` 第一次运行，`success`（挂载此时已经齐全，它没有需要补的）。 |
| 14:48:57 | stall 探针：`verdict=ok`。 |

## 逐项核对（runbook 第 7 节的检查清单）

| 检查 | w2 | w3 |
|---|---|---|
| `findmnt -t nfs4` | 5 处，来源与重启前相同 | 3 处，来源与重启前相同 |
| `/scratch` 本身不是挂载点 | 是 | 是 |
| runs 的来源 | w2 的导出 | w2 的导出 |
| `systemctl is-active` | slurmd、munge、nfs-server、chrony、`nhms-mounts-ensure.timer` 均 `active` | 另加 slurmctld、slurmdbd、MariaDB，均 `active` |
| 失败的系统单元 | 无（重启前 `fwupd-refresh.service` 的失败项随重启消失） | 无 |
| 系统级文件 `sha256sum -c --strict` | 4 个全 OK | 3 个全 OK |
| SMT | `smt/active` = 0，`smt/control` = `off`，`nproc` = 40 | `smt/active` = 0，`nproc` = 40 |
| 生产用户的 user manager | `user@1103.service` 仍为 `masked` / `inactive`；`loginctl list-users` 里没有生产用户；没有 linger；没有 uid 1103 的进程 | `active`（linger） |
| runs 挂载点下面的目录 | — | 仍是 `root:root`、`0000` |
| `sinfo -N` | `idle` | `idle` |
| 生产用户 `systemctl --user --failed` | — | 空 |
| `nhms-*` 定时器 | — | 9 个都有下一次触发时间：scheduler、stall-health、refresh-timer-health、journal-backup、file-provider-refresh、evidence-retention、journal-retention、state-index-capacity、state-index-prune |
| gateway | — | `active`，启动后没有重启过 |
| 告警 | — | 14:30Z 之后生产用户的日志里没有 `SENT`、没有 `timer_stopped` |

## 与预期不同或值得记下的

- **不需要 `nhms-mounts-ensure` 自愈。** 每次只重启一台，另一台的导出始终在，所以开机时挂载一次到位，slurmd 随即起来。"两台同时冷启动、先起来的一台挂不上对方"这条路径这次没有走到。
- **user manager 没有先于 `/scratch` 挂载起来。** runbook 预计"读 `EnvironmentFile` 的单元第一次可能失败"，这次没有发生：没有失败单元，gateway 一次起来。
- **scheduler 定时器开机后约 40 秒就触发了第一趟 pass**（14:42:43），不是 `OnBootSec=2min` 字面上的两分钟：user manager 起来时定时器被激活，`OnActiveSec=30s` 先到。
- **w2 重启期间 w3 上没有任何进程挂住。** w2 重启后，w3 的 runs 挂载（`hard`）自己恢复，生产用户 14:38 能正常列出目录。
- **检查 runs 是否可读要用生产用户或 root。** 演练中有一步用操作账号去 `ls` runs 目录，得到的是 `Permission denied`（该账号对这个目录没有权限），一度被读成"挂载没恢复"。挂载本身没有问题。

## 没有验证的

- **w2 不在时 w3 的 slurmd 不起**（#3359 条目 2 的"w2 不在"场景）：按 owner 的安排没有做这一轮，仍然只有配置层面的依据（slurmd 的 `RequiresMountsFor` 含 runs；挂载点下面的目录是 `root:root 0000`）。
- **两台同时断电后的冷启动顺序**：这次是逐台重启。
- **重启后的第一趟真正提交作业的 pass**：演练后的几趟 pass 都没有待处理的 cycle。下一趟提交作业的 pass 预计在 23:1xZ 前后，到时在 #3359 上补一行。
- **有控制台时才能确认的事**：开机自检和 GRUB 阶段的耗时、是否有交互提示，这次看不到。

## 演练之外看到的

- 两台主机上 `apt-daily-upgrade`（unattended-upgrades）每天清晨运行。
  - w3 上 2026-12-01 06:39Z 和 2026-12-02 06:50Z 各有一次：升级库包之后 `nfs-server.service` 被停止再启动，同一秒日志里还有一条 `umount.nfs4: /scratch/frd_muziyao: device is busy`。
  - 也就是说，包升级会重启生产 NFS 服务端（带来 90 秒 grace），并且尝试过卸载 scratch 的 loopback 挂载，只是因为挂载正忙才没有卸掉。
  - w2 同期也有两次 nfs-server 重启。
  - 没有在本演练里处理，见 #3517。
