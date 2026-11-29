# 2026-11-29 调度器 stderr 文件一次性归档（#3477）

Owner 裁定（2026-11-29，#3477 选项 a）：把调度器 unit 的 stderr 文件移走一次，不动 stdout 文件，不加轮转。
执行人：orchestrator，经生产用户在计算控制主机 `w3` 上执行。scheduler timer 全程没有停。

## 为什么

`nhms-compute-scheduler.service` 的 `StandardError=append:` 指向
`/scratch/frd_muziyao/nhms-prod/workspace/scheduler/logs/nhms-compute-scheduler.err`。这个文件的行没有时间戳，
最后一次写入是 2026-11-22T06:44:06Z，早于 2026-11-23 的切换：里面全是原 node-22 主机写的行。值守时
`tail` 它，读到的是另一台主机的旧报错（#3443 已在 runbook 里加了先比修改时刻的步骤）。

## 执行前（只读，08:13:40Z）

| 项 | 读数 |
| --- | --- |
| unit | `Type=oneshot`；`StandardError=append:…/scheduler/logs/nhms-compute-scheduler.err`（unit 文件原文） |
| logs 目录 | mode `700`，owner 生产用户，NFS |
| `.err` | 3 543 249 字节，5 413 行，mode `644`，mtime 2026-11-22T06:44:06Z，inode 16793023 |
| `.log` | 17 600 053 字节，69 816 行，mtime 2026-11-29T08:13:36Z，inode 16793024 |
| 闸门 | `.err` 的 mtime 早于 2026-11-23T00:00:00Z，否则脚本拒绝（不是裁定覆盖的那个文件） |

仓库里没有任何代码读这个目录（`grep` `scheduler/logs`、两个文件名，`scripts/ services/ workers/ packages/ infra/`
下除 unit 文件本身外无命中）。

## 执行（08:14:49Z）

1. 等到一趟 pass 结束：`nhms-compute-scheduler.service` 不在 `activating`，上一次结束在 60 秒之内（实际 0 秒）。
2. `mkdir -p …/scheduler/logs/archive`，mode 与 logs 目录相同（`700`）。
3. 再读一次 service 状态（`inactive`），`mv -n` 到
   `…/scheduler/logs/archive/nhms-compute-scheduler.err.through-20261122T064406Z`（同一文件系统内的改名）。

读回：归档文件 inode 16793023、3 543 249 字节、5 413 行、mtime 不变——就是原来那个文件；`.err` 路径已空；
`.log` 的 inode 仍是 16793024（没有动）。

## 执行后

| 项 | 读数 |
| --- | --- |
| 下一趟 pass | 2026-11-29T08:18:57Z 启动，`scheduler_2026112908_89acb9837136`，08:20:15Z 结束，`Result=success`，`ExecMainStatus=0` |
| 新 `.err` | 由这一趟启动时重建：inode 16793577，mode `644`，0 字节（这一趟没有往 stderr 写东西） |
| `.log` | 继续追加（69 819 行，08:19:03Z） |
| 归档目录 | `archive/`，mode `700`，一个文件 |

验收对照（#3477）：移动前的大小 / 行数 / mtime、归档位置、无活动 pass 的检查、移动后第一趟 pass 重建文件，均在
上表。新文件里没有任何切换之前的行（它是空的）。

## 副作用与没有做的

- 以后拿 `.err` 的行数做前后对比的读数从 0 重新开始，跨 2026-11-29T08:14:49Z 不可比。`.log` 不受影响。
- 没有加轮转；`.log` 没有归档（它的行带日期）。
- 回退：在 pass 间隙把归档文件 `mv` 回原路径即可（当前的 `.err` 先移开）。
- 传到 `/tmp` 的临时脚本已删除。脚本没有打印任何文件内容。
