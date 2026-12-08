**分册：下载健康告警**

本页是当前生产值守手册的 §14 分册（#3534 新增）。
索引与全部分册入口见 [`../current-production-ops.md`](../current-production-ops.md)。

## 14. 下载健康告警（download health alert）

2026-12-06 `nhms-node27-download@IFS.service` 在一条不再发数据的连接上以 `activating` 状态停了
5 小时 45 分钟，**没有任何告警**：下载 unit 是不带启动超时、不挂 `OnFailure=` 的 oneshot；
`activating` 不是 `failed`；§10 前沿车道的停摆时钟会被另一个源的进展重置；§11 覆盖车道与 §13
解析车道看的是别的东西。那次停摆是碰巧被人看到的。#3531 去掉了那个成因，但换一种成因的下一次
停摆照样无声。`nhms-node27-download-health-alert.timer`（每 30 分钟，`:10` / `:40`，
`scripts/node27_download_health_alert.py`）补的就是这个探测器。

autopipe 是同一种几何（#3557）：`nhms-node27-autopipe.service` 也是不带启动超时的 oneshot，并且
有意不挂 `OnFailure=`（#2529：瞬时 rc=1 的 tick 不值得每次发信）。一个 tick 卡住就一直是
`activating`，timer 之后的触发都不起作用，publish / coverage / MVT 一起静默停住；§10 前沿车道要到
停摆阈值（生产 48 h）才响，§13 解析车道的被观察集靠 autopipe 的 tick 续期、约 6 h 后反而变空。
所以本探针每趟也查 autopipe unit。脚本、unit、状态路径和 capability 的名字仍叫 download-health，
那是历史名，范围已包含 autopipe。

探针只读：只执行 `systemctl --user show`，不改任何 unit 的状态；不在 object-store 根下写任何东西；
不连数据库；自己没有发信代码。它唯一写的是自己的状态文件（连同旁边的锁文件 `<path>.lock` 和原子替换
用的临时文件）。

### 14.1 判据

每个源（默认 `GFS`、`IFS`）各查两项，任一成立即 breach：

- **(A) 运行过久 `run_too_long:<SRC>`**：`nhms-node27-download@<SRC>.service` 处于运行态
  （`activating` / `active` / `deactivating` / `reloading`），且本次运行已持续 ≥ 上限（默认 90 分钟）。
  运行起点取 unit 的 `InactiveExitTimestampMonotonic`（oneshot 没有 `ActiveEnterTimestamp`），
  与单调时钟的当前值相减。**不问原因**：只要超过上限就是 breach（见 §14.3 的两种"慢但在走"）。
  unit 为 `inactive` 或 `failed` 时 (A) 通过——下载失败是 runner 的正常重试路径，真正要紧的
  "cycle 没到"由 (B) 负责。
- **(B) cycle 未齐 `cycle_incomplete:<SRC>:<YYYYMMDDHH>`**：**到期 cycle** 是允许小时
  （`NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC`）上满足 `cycle 时刻 + 期限 ≤ 现在` 的最新一个
  cycle（期限默认 GFS 10 h、IFS 12 h）。它的就绪判定与 scheduler、下载 runner 用的是同一条
  （`nfs_raw_manifest_readiness`，参数与 runner 的 `_raw_cycle_readiness` 相同）。只要状态不是
  `ready`——没有 manifest、manifest 里的文件缺失或为空、object-store 根不存在或不可读——就是 breach。
  还没到期限的更新 cycle 不查。
  除到期 cycle 外，还查 **runner 连续性窗口里比它更老的每一个允许 cycle**（#3545），每个未就绪的
  cycle 各算一条 breach。窗口起点按 runner 对该源单独跑一趟时的规则算：下载 env 文件里设了
  `NODE27_DOWNLOAD_CONTINUITY_START_TIME` 就用它；否则是 runner 的最新允许 cycle 往前
  `NODE27_DOWNLOAD_CONTINUITY_LOOKBACK_DAYS`（默认 14 天）之内、该源**已有 manifest 文件**的最老
  cycle；两者都没有时只查到期 cycle。到期 cycle 无论窗口起点在哪都查。
- **autopipe 运行过久 `run_too_long:autopipe`**（#3557）：规则与 (A) 相同，对象是
  `nhms-node27-autopipe.service`，上限是单独的旋钮（默认 180 分钟）。每趟都查，与
  `NHMS_DOWNLOAD_HEALTH_SOURCES` 配了哪些源无关。unit 为 `inactive` 或 `failed` 时通过——失败的
  tick 归 §13。上限量的是**一个 tick**：2026-11-13 … 12-07（日志轮转所及的 25 天）共 2789 个
  tick，全部 rc=0，最长 5394 秒（89.9 分钟），p99 2986 秒，没有一个达到 90 分钟；180 分钟是最长
  健康 tick 的两倍，owner 2026-12-07 定。
- **看不见 ≠ 正常**：`systemctl` 失败 / 超时 / 返回不可用的结果、下载 unit 或 autopipe unit 未加载
  （`LoadState` 不是 `loaded`）、配置或下载 env 文件读不成、就绪判定抛异常、状态文件损坏或写不了
  ——一律**退 2**，不报 OK，状态文件不动。

**去重**：状态文件按 breach key 各存一条 `{first_observed_at, last_alerted_at}`。breach 第一次
出现时退 1（发信）；持续期间每个重告间隔（默认 6 h）至多再退 1 一次，其间退 0 并在 `VERDICT`
里标 `suppressed=`；breach 消失即删条目，再出现立刻告警。(B) 每个 cycle 一个 key、各自计重告
间隔；cycle 就绪、滑出窗口或被运维移到窗口起点之前，它的 key 即删除。同一个 tick 里多个 key
到期只发一封信。条目里晚于当前时刻的时间（主机时钟回拨过）不压制告警：
该 breach 本趟就发信，条目里晚于当前时刻的时间改写为当前时刻，之后照常按重告间隔。

**退出码**：

| 情况 | 退出码 | 状态文件 |
|---|---|---|
| 配置错误、状态文件错误（读不了 / 损坏 / 锁文件打不开或打不上时间戳 / 写失败）、锁被占超过 10 分钟、任何"看不见" | 2 | 不写 |
| 否则，至少有一条到期该告警的 breach | 1 | 写 |
| 否则（没有 breach，或 breach 都在重告间隔内） | 0 | 写 |

另一个实例持锁不超过 10 分钟 → 打一行说明、退 0（跳过一个 tick 不是告警）；超过 10 分钟 → 退 2
（`code=STATE reason=lock_held`：持锁的那一趟卡住了，探针已经看不见任何东西，见 §14.3）。持锁的
一趟拿到锁后把锁文件的 mtime 写成自己的当前时刻，占用时长按它计。**退 2 每个 tick 都发信、不去重**
（与 §11、§13 同口径：坏掉的观察者本身就是要人处理的事）。object-store 根不可读之所以是带去重的
(B) breach 而不是退 2，是因为那是探针**看到了**的东西。同一趟里既有 breach 又有"看不见"时退 2，
报告里仍列出 breach。

### 14.2 邮件怎么读

告警就是非零退出：unit 挂 `OnFailure=nhms-node27-unit-failure-alert@%n.service`，handler 邮寄
`journalctl -n 30`。stdout / stderr **留在 journal**，报告至多 24 行，`VERDICT` 块在最后：

```text
download-health: source=IFS check=run state=activating run_minutes=345 max_minutes=90 result=BREACH
download-health: source=IFS check=cycle cycle=2026120600 deadline_hours=12 readiness=missing reason=manifest_not_found result=BREACH
download-health: source=GFS check=run state=inactive result=ok
download-health: source=GFS check=cycle cycle=2026120612 deadline_hours=10 readiness=ready result=ok
download-health: unit=autopipe check=run state=inactive result=ok
VERDICT: FAIL breaching=run_too_long:IFS,cycle_incomplete:IFS:2026120600 due=run_too_long:IFS,cycle_incomplete:IFS:2026120600
VERDICT: runbook=docs/runbooks/production-ops/download-health-alert.md
```

- `breaching=` 是当前全部 breach，`due=` 是本次触发发信的那些（其余在重告间隔内）。每个列表
  最多列 8 个 key，多出的写成末尾一项 `+<n>`；全部 key 在状态文件里。`run_too_long:autopipe`
  在每个列表里都排第一个，不会被挤进 `+<n>`。
- 每份报告有一行 autopipe（#3557）。没问题时它排在各源之后、`VERDICT` 块之前；breach 或出错时
  与其它出问题的检查一起排在前面：

  ```text
  download-health: unit=autopipe check=run state=activating run_minutes=200 max_minutes=180 result=BREACH
  ```

- 某个源查了更老的 cycle 时，它的 cycle 行后面多一行汇总（没有更老的 cycle 可查时没有这一行）：

  ```text
  download-health: source=IFS check=backlog from=2026112400 cycles=27 not_ready=2 oldest=2026112412 newest=2026120100 result=BREACH
  ```

  `from=` 是查到的最老 cycle，`cycles=` 是查了多少个更老的 cycle，`not_ready=` 是其中未就绪的
  个数，`oldest=` / `newest=` 是未就绪里最老和最新的一个；全部就绪时是 `not_ready=0 result=ok`。
- `VERDICT: OK`：没有 breach。`VERDICT: OK suppressed=<keys> realert_hours=<n>`：有 breach，但都在
  重告间隔内（这种 tick 不发信，只在 journal 里）。
- `VERDICT: ERROR code=<CODE> …`：退 2。`CODE` 为 `CONFIG`（某个值非法：探针自己的旋钮，或下载
  env 文件里的允许小时 / 启动延迟 / 连续性窗口取值）、`DOWNLOAD_ENV`（下载 env 文件读不了，或需要的 key 缺失 /
  写法不规范）、`STATE`（状态文件 / 锁）、`SYSTEMCTL`（查不到 unit 状态）、`READINESS`
  （就绪判定抛异常），后面带出问题的 key、unit 或路径和一个 `reason=`。同一趟里还有 breach 时，
  多一行 `VERDICT: breaching=…`，对应的检查行标 `result=ERROR`：

  ```text
  download-health: source=GFS check=run reason=load_state:not-found result=ERROR
  download-health: source=GFS check=cycle cycle=2026120612 deadline_hours=10 readiness=ready result=ok
  download-health: source=IFS check=run state=activating run_minutes=345 max_minutes=90 result=BREACH
  download-health: source=IFS check=cycle cycle=2026120612 deadline_hours=12 readiness=ready result=ok
  download-health: unit=autopipe check=run state=inactive result=ok
  VERDICT: ERROR code=SYSTEMCTL unit=nhms-node27-download@GFS.service reason=load_state:not-found
  VERDICT: breaching=run_too_long:IFS
  VERDICT: runbook=docs/runbooks/production-ops/download-health-alert.md
  ```

  配置类错误发生在任何检查之前，只有两行（例：`VERDICT: ERROR code=CONFIG
  key=NHMS_DOWNLOAD_HEALTH_REALERT_HOURS reason=not_finite` 加 runbook 行）。
- 另一个实例持锁（不超过 10 分钟）时只有一行 `download-health: another pass holds the lock; tick skipped`，退 0。
  超过 10 分钟时是 `VERDICT: ERROR code=STATE path=<锁文件> reason=lock_held held_minutes=<分钟数>` 加 runbook 行，退 2。
- 报告只打印 unit 状态、数字、cycle 编号、就绪判定的 `status` / `reason`、异常类名和运维配置的
  路径；**不打印**下载 env 文件的任何一行，也不打印异常消息。

### 14.3 处置

**`run_too_long:<SRC>`**——先分清"卡死"还是"慢但在走"：

```bash
systemctl --user show nhms-node27-download@<SRC>.service -p ActiveState,SubState,InactiveExitTimestamp --no-pager
tail -n 40 /home/nwm/node27-download-logs/download-<gfs|ifs>.log
ls -lt /home/ghdc/nwm/object-store/raw/<gfs|IFS>/<cycle>/ | head
```

raw 目录用的是存储名：GFS 是小写 `raw/gfs/`，IFS 是大写 `raw/IFS/`；日志文件名两个源都是小写。
目录里除数据文件外还有 `manifest.json`；两个源在 cycle 没下完时都另有 `download-progress.json`
（每存好一个文件重写一次，文件齐全后删除）和 `delivery.json`（每个文件由哪个镜像 / backend 交付，
每下完一个文件重写一次，cycle 完成后保留；GFS 的自 #3561 上线后的 cycle 才有）。`ls -lt` 的第一行
常常是这些 JSON：它们刚被重写，同样说明下载在走。

- 日志和 raw 目录在最近几分钟内还有新文件 → 慢但在走，不用动；这封信的意思只是"这一趟超过了
  上限"。上限是 owner 定的 90 分钟：2026-11-25 … 12-07 的 24 次真实 IFS 下载里有 2 次超过 90
  分钟并正常结束（131.0、150.4 分钟），GFS 24 次里有 1 次（118.5 分钟）；这些都早于 #3531 / #3536 /
  #3535 上线。反复收到这类信且每次都正常结束，就该重测运行时长再调 §14.4 的上限，而不是忽略。
- **上游发布晚不会让一趟超时**：两个 adapter 都不在命令内等上游。所有可达的源都没有某个文件
  时命令立刻失败（IFS：#3536；GFS：#3555，错误码 `HTTP_404`），已存好的文件记在
  `download-progress.json` 里，由下一个 timer tick 接着下。所以一趟超过上限只有上下两种情况：
  慢但在走，或卡死。（#3555 上线前的 GFS 版本会在命令内轮询未发布的文件，最长 6 小时。）
- 日志长时间没有新行、raw 目录没有新文件 → 卡死。**重启下载 unit 是生产动作，先得到 owner 的
  放行**；本探针不做任何自愈。记下 `InactiveExitTimestamp` 与日志最后几行
  再处理。

**`run_too_long:autopipe`**——一个 autopipe tick 已经跑了至少上限那么久。先分清"卡死"还是
"长 tick 在走"：

```bash
systemctl --user show nhms-node27-autopipe.service -p ActiveState,SubState,InactiveExitTimestamp --no-pager
tail -n 5 /home/nwm/autopipe-logs/autopipe.log
pgrep -af 'node27_autopipe_cron|node27_autopipeline|node27_refresh_coverage|node27_mvt_prewarm'
ps -o pid,etime,time,stat,args -p <上一条给出的 python 进程号>
```

- **日志不动不等于卡死**：wrapper 在 tick 开始写 `autopipe: start`；ingest 阶段中途不打进度，
  只在结束时写 `phase=ingest elapsed_sec=…`；coverage 和 MVT 两个阶段开始、结束各写一行
  （`coverage backstop (…)` / `national MVT prewarm (…)` 是**开始**，`phase=<name> elapsed_sec=…`
  是结束）；最后是 `done rc=…`。所以最后一行说的是"正在哪个阶段"，一个健康的长 tick 也可以几十
  分钟没有新行。看进程：隔一分钟再跑一次 `ps`，`TIME`（累计 CPU）在涨，或 §9.2 的 `pg_stat_activity`
  里 ingest 角色的语句在换 → 长 tick 在走（停机后的追赶、首次 seed）。不用动，结束后 key 自动
  清除。事先知道要做大追赶时，可以把 §14.4 的 autopipe 上限临时调高，做完调回。
- 进程在，但 CPU 时间不涨、状态长期是 `D`（不可中断睡眠，多半卡在 NFS 上），或数据库里同一条
  语句一直在等锁 → 卡死。这期间 timer 的后续触发都不起作用，publish / coverage / MVT 不再更新。
  **杀进程、重启 autopipe unit 都是生产动作，先得到 owner 的放行**；本探针不做任何自愈。先记下
  `InactiveExitTimestamp`、日志最后几行和进程树再处理。
- 进程已经不在而 unit 仍是运行态：记下 `systemctl --user status nhms-node27-autopipe.service`
  的输出，同样先放行再动。
- 这封信每个重告间隔（默认 6 h）至多一封，tick 结束即清除。§10 前沿车道和 §13 解析车道对卡死的
  tick 要么晚得多、要么看不到（见本页开头），不必等它们。

**`cycle_incomplete:<SRC>:<cycle>`**——这个 cycle（到期 cycle，或窗口里更老的 cycle）的原始数据没齐：

```bash
ls /home/ghdc/nwm/object-store/raw/<gfs|IFS>/<cycle>/ | grep -vc '\.json$'   # 数据文件数，不含 JSON
systemctl --user list-timers 'nhms-node27-download@*' --no-pager
tail -n 60 /home/nwm/node27-download-logs/download-<gfs|ifs>.log
```

- `readiness=missing reason=manifest_not_found`：这一 cycle 的下载还没开始或没写出 manifest。看
  下载 timer 是否在跑、上一趟的退出码与日志。
- manifest 在、文件缺（`raw_files_missing` 一类）：下载中断或还在补。#3533 之后未完成的一趟保留
  已落盘文件，下一趟只下剩余的；连续几趟都卡在同一个文件上时看日志里的错误码
  （`HTTP_404` = 上游还没发布，`RATE_LIMITED`，`NETWORK_ERROR`）。
- **IFS 的 `RATE_LIMITED` / `rate_limited` 在 node-27 上多半仍是"上游还没发布"**（#3558）。aws 镜像是缺省
  顺序里第一个被问的，它对 node-27 的 GET 经常回 S3 `SlowDown`（HTTP 503；实测见
  [`2026-12-07-issue-3544-ifs-mirror-missing-object-status.md`](../receipts/2026-12-07-issue-3544-ifs-mirror-missing-object-status.md)）。
  终局规则里"有镜像被限流或在冷却中"排在"未发布"前面，所以 aws 回 503、其余镜像都回 404 时，这个文件记的是
  `RATE_LIMITED`（探测阶段则是 `rate_limited`），不是 `HTTP_404`（`unavailable`）。退出码与调度行为两者相同，
  差别只在标签。区分办法：
  - 下载：日志里 `Download failed for IFS <cycle>: RATE_LIMITED IFS download rate limited across sources <列表> for <文件>`
    的列表**只列被限流或冷却中的镜像**。只有 `aws` ⇒ 其余镜像都答了、都没有这个文件 ⇒ 按"还没发布"处理，等
    下一趟。列表里出现 `azure` / `google` / `ecmwf` 才是那些镜像也在限流。
  - 探测（明细 `result` 里的 JSON）：`attempted_sources` 每个镜像一条 `status`。`aws` 为 `rate_limited`、其余为
    `unavailable` ⇒ 还没发布。
  - aws 的 503 本身不用处置：下载路径被限流一次后，在冷却期内（`IFS_SOURCE_COOLDOWN_SECONDS`，缺省 1800 s）
    不再问它，每条命令多花的只是几次立即返回的请求。连续多个 cycle 都是 `RATE_LIMITED` 且列表含 aws 以外的
    镜像时，才按限流排查。
- 上面两种情况都可能是命令根本没启动——新 cycle 从一开始就这样时连 manifest 都不会写出。下载日志里每趟的
  明细是下面两种之一，处置都见 `service-bringup.md` §3.1：
  - `DOWNLOAD_TMPDIR_UNAVAILABLE`（`return_code: 126`）：runner 准备不出该 source 的临时目录。
  - `DOWNLOAD_COMMAND_NOT_STARTED`（`return_code: 127`，#3583）：命令本身起不来（脚本或它的解释器缺失、
    没有可执行位、主机起不了新进程）。
- object-store 根不存在 / 不可读：两个源会同时 breach，先查 NFS 挂载（`findmnt -T /home/ghdc/nwm/object-store`）。
- **runner 本来就不会去下到期 cycle 的三种情况**，(B) 会照样发信，属预期：
  1. 用 `NODE27_DOWNLOAD_CYCLE_TIME` 显式回补某个 cycle 期间；
  2. `NODE27_DOWNLOAD_CONTINUITY_START_TIME` 晚于到期 cycle；
  3. 某个源被从 `NHMS_NODE27_DOWNLOAD_SOURCES` 里拿掉（此时把它也从本探针的
     `NHMS_DOWNLOAD_HEALTH_SOURCES` 里拿掉）。
- 有意暂停下载 timer 时，(A) 不会响；到下一个期限 (B) 会响一次，之后按重告间隔。
- **一个永远下不齐的旧 cycle**（`check=backlog` 行里 `oldest=` 长期不变，下载日志每个 tick 都在
  同一个 cycle 上失败，例如上游已不再提供）：runner 在最新 cycle 就绪后每个 tick 都重试窗口里
  最老的未就绪 cycle，它不走，后面的旧 cycle 也排不上队；探针每个重告间隔发一封信，直到处置。
  处置是模板 `infra/env/node27-download.example` 写明的两步，**改下载 env 文件是生产动作，每一步
  都先得到 owner 的放行**：
  1. 在下载 env 文件里把 `NODE27_DOWNLOAD_CONTINUITY_START_TIME` 设到这个 cycle 之后
     （`YYYYMMDDHH` 或 `YYYY-MM-DDTHH:MM:SSZ`，不加引号）。之后 runner 不再重试它，探针下一趟
     删掉它的 key、不再发信。
  2. 等这个 cycle 滑出回看窗口（早于 runner 的最新允许 cycle 减
     `NODE27_DOWNLOAD_CONTINUITY_LOOKBACK_DAYS`，默认 14 天）后，**把这一行删掉**。显式起点不受
     回看天数约束：不删的话，raw retention 按期删掉起点之后的旧 cycle 时，runner 会回头重下
     它们，本探针也会把它们逐个报成 breach（每天多两个 key，每个重告间隔一封信）。

  §10 前沿车道和 §11 覆盖车道比的都是前沿（最大值），中间缺一个旧 cycle 它们不会响——旧 cycle
  只有本车道在看。
- 停机后的回补期间，窗口里尚未补完的旧 cycle 同样是 backlog：首封立即发，之后按重告间隔，
  补完自动清除。
- 残余：探测窗口起点时某个 manifest 路径瞬时出错（例如 NFS stale handle），这一趟窗口会从更晚的
  cycle 开始，更老的 key 被删除，下一趟恢复后这些 cycle 会立即重发一封。持续性的错误会让 runner
  自己在同一路径上失败。

**`VERDICT: ERROR`**：

| code | 含义 | 先看 |
|---|---|---|
| `SYSTEMCTL` | `systemctl --user show` 失败 / 超时 / unit 未加载 / 返回的状态或时间戳不可用 / 输出不是 UTF-8（`reason=undecodable_output`）。`unit=` 点名是哪个 unit：下载 unit 或 `nhms-node27-autopipe.service` | `systemctl --user status <报告里的 unit>`；user manager 是否在（`loginctl show-user nwm -p Linger`）。autopipe unit 未加载（`reason=load_state:not-found`）时每个 tick 一封信：autopipe 没装等于展示面不再更新，本身就要处理 |
| `DOWNLOAD_ENV` | 下载 env 文件不存在，或需要的 key 缺失 / 重复 / 形状不规范（`reason=missing_or_empty` / `assigned_twice` / `not_a_plain_assignment` / `value_shape`，带 `line=<行号>`） | 报告里点名的 key。探针只认从行首开始的 `KEY=value`，值只能由字母、数字和 `_ . / : , @ % + -` 组成；带引号、`export`、行首空白、`$` 的写法一律拒绝（shell 与探针可能读出不同的值） |
| `CONFIG` | 报告里点名的 key 取值非法：探针自己的旋钮（§14.4）；下载 env 文件里的 `NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC`（`reason=not_utc_hours`）或 `NODE27_DOWNLOAD_CYCLE_DELAY_HOURS[_<SRC>]`（`reason=not_hours_in_0_72`）、`NODE27_DOWNLOAD_CONTINUITY_LOOKBACK_DAYS`（`reason=not_days_in_0_90`，只在没设起点时读）或 `NODE27_DOWNLOAD_CONTINUITY_START_TIME`（`reason=not_a_cycle_time`；`reason=parser:<异常类名>` 是解析模块导入失败，按 `READINESS` 行查部署 checkout）；或某个源的期限不晚于 runner 的启动延迟（`reason=deadline_not_after_delay`，那样 (B) 每个 cycle 都会响） | 看 `key=` 属于哪个文件再改：探针旋钮见 §14.4，后两类改的是下载 env 文件或期限 |
| `STATE` | 状态文件损坏、锁文件打不开或打不上时间戳（`reason=lock:<异常类名>`）、状态写失败 | 状态文件不会被自动重建：看过内容后手工移走，下一趟从空状态开始（当前 breach 会重发一次） |
| `STATE`（`reason=lock_held`） | 另一趟探针持锁超过 10 分钟（`held_minutes=`）。状态文件没有问题，不要动它 | 找卡住的探针进程（`pgrep -af node27_download_health_alert`）和 object-store 挂载（卡在 NFS 读上的进程处于不可中断睡眠，杀不掉）。锁被占期间每个 tick 一封信；进程消失后自动恢复。挂载一时修不好、要先停信：用 §14.5 末尾的停用命令停 timer |
| `READINESS` | 就绪判定**抛了异常**（`reason=` 是异常类名）。object-store 上的权限 / I/O 错误不走这里——就绪判定把它们报成 `invalid`，那是 (B) breach；走到这里的是判定代码本身导入失败或出错（例如部署 checkout 不完整、`.venv` 缺依赖） | 探针只打印异常类名，手跑得到的信息与邮件相同。要看完整 traceback，在部署 checkout 里先直接导入判定模块：`cd /home/nwm/NWM && PYTHONPATH=/home/nwm/NWM .venv/bin/python -c "import services.orchestrator.source_cycle_raw_manifest"`。导入成功说明是判定在运行时抛的异常：用报告里那一行的 source 与 cycle 直接调用它（只读），例如 `PYTHONPATH=/home/nwm/NWM .venv/bin/python -c "from datetime import UTC, datetime; from pathlib import Path; from services.orchestrator.source_cycle_raw_manifest import nfs_raw_manifest_readiness as f; print(f(source_id='IFS', cycle_time=datetime(2026, 12, 6, 0, tzinfo=UTC), object_store_root=Path('/home/ghdc/nwm/object-store'), object_store_prefix='<下载 env 里的 OBJECT_STORE_PREFIX>'))"` |

### 14.4 旋钮

全部可选，写在 `infra/env/node27-download-health-alert.env`（unit 以 `-` 前缀读取，文件不存在即
全默认；模板 `infra/env/node27-download-health-alert.example`）：

| env | 默认 | 约束 |
|---|---|---|
| `NHMS_DOWNLOAD_HEALTH_RUN_MAX_MINUTES`、`…_GFS` / `…_IFS` | 90 | 有限数，≥ 0，≤ 4320（72 h；超出 → `CONFIG reason=out_of_range`）；按源的 key 优先。0 = 任何运行中的 unit 都 breach（仅手跑 receipt 用） |
| `NHMS_DOWNLOAD_HEALTH_AUTOPIPE_RUN_MAX_MINUTES` | 180 | 有限数，≥ 0，≤ 4320；只管 autopipe unit，下载的上限不影响它，反之亦然。没有关掉这项检查的开关，也没有改 unit 名的旋钮 |
| `NHMS_DOWNLOAD_HEALTH_CYCLE_DEADLINE_HOURS_GFS` / `_IFS` | 10 / 12 | 有限数，> 0，≤ 72；必须晚于 runner 对该源的启动延迟 |
| `NHMS_DOWNLOAD_HEALTH_REALERT_HOURS` | 6 | 有限数，> 0 |
| `NHMS_DOWNLOAD_HEALTH_SOURCES` | `GFS,IFS` | 只能是 `GFS`、`IFS`，至少一个 |
| `NHMS_DOWNLOAD_HEALTH_STATE_PATH` | `/home/nwm/node27-download-health-alert/state.json` | 绝对路径；锁文件为 `<path>.lock` |
| `NHMS_DOWNLOAD_HEALTH_DOWNLOAD_ENV_FILE` | `/home/nwm/NWM/infra/env/node27-download.env` | 绝对路径 |
| `NHMS_DOWNLOAD_HEALTH_SYSTEMCTL` | `/usr/bin/systemctl` | 绝对路径 |

**下载 env 文件里有下载角色的数据库 URL，所以它不交给探针进程**：unit 没有为它写
`EnvironmentFile=`，脚本把它当文本读，只留下这几个 key 的赋值：`OBJECT_STORE_ROOT`、
`OBJECT_STORE_PREFIX`、`NHMS_NODE27_DOWNLOAD_ALLOWED_CYCLE_HOURS_UTC`、
`NODE27_DOWNLOAD_CYCLE_DELAY_HOURS` 与 `NODE27_DOWNLOAD_CYCLE_DELAY_HOURS_<SRC>`、
`NODE27_DOWNLOAD_CONTINUITY_START_TIME`、`NODE27_DOWNLOAD_CONTINUITY_LOOKBACK_DAYS`（后两个可缺省，
取值规则与 runner 相同）。其余各行不进入进程环境、状态文件和输出。

### 14.5 安装（部署步骤，#3534 的 PR 不做）

装 unit 与启用 timer 是生产动作，**需要 owner 放行**，并且启用请求要附一份 #3531 / #3536 / #3535
上线之后重新量的下载运行时长（§14.3 里的数字都早于这三项）。

**不要手工 `start` 这个 unit 来验证接线**：它挂着 `OnFailure=`，一旦退非零就会发真邮件。验证用
手跑脚本、状态路径指到临时目录：

```bash
ssh -p 32099 nwm@210.77.77.27
cd /home/nwm/NWM
mkdir -p /home/nwm/tmp/dlh-receipt
NHMS_DOWNLOAD_HEALTH_STATE_PATH=/home/nwm/tmp/dlh-receipt/state.json \
  PYTHONPATH=/home/nwm/NWM .venv/bin/python scripts/node27_download_health_alert.py; echo "rc=$?"
```

预期 `VERDICT: OK`、`rc=0`（有下载正在进行且已超过上限、或到期 cycle 确实未齐时，按 §14.3 读）。
报告里有一行 `unit=autopipe check=run`：两个 tick 之间是 `state=inactive`，正赶上 tick 在跑时是
`state=activating run_minutes=<n> max_minutes=180 result=ok`。
手跑不经过 unit，不触发 handler，不发信。确认无误后安装并启用：

```bash
install -m 644 infra/systemd/nhms-node27-download-health-alert.service ~/.config/systemd/user/
install -m 644 infra/systemd/nhms-node27-download-health-alert.timer   ~/.config/systemd/user/
systemctl --user daemon-reload
systemd-analyze --user verify nhms-node27-download-health-alert.service
systemctl --user enable --now nhms-node27-download-health-alert.timer
systemctl --user list-timers 'nhms-node27-download-health-alert.timer' --no-pager
```

timer 的第一次触发就是第一次真实运行；之后看 `journalctl --user -u
nhms-node27-download-health-alert.service -n 30 --no-pager`。

停用：

```bash
systemctl --user disable --now nhms-node27-download-health-alert.timer
```

状态文件可以留着；再次启用时，仍然存在的 breach 按各自的 `last_alerted_at` 继续去重。
timer 在每日资源治理审计的清单里（#3593）：disable 着跨过审计的 tick（04:10 UTC），审计就报
`SYSTEMD_TIMER_NOT_ENABLED` 并发信，每天一封，直到重新 enable。临时暂停用
`systemctl --user stop`（审计不看 timer 是否在跑，只看装没装、启没启用）；长期停用走 PR 把它写进
`scripts/node27_resource_governance.py` 的 `NOT_EXPECTED_UNITS` 并给出理由。
