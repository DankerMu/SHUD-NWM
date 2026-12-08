**分册：解析失败驻留告警**

本页是当前生产值守手册的 §13 分册（#2529 新增）。
索引与全部分册入口见 [`../current-production-ops.md`](../current-production-ops.md)。

## 13. 解析失败驻留告警（parse-failure residency alert）

2026-09-19 两趟 autopipe tick（tick #16 `05:55:40Z→06:30:56Z`、tick #17
`06:30:56Z→06:53:36Z`）以 `rc=1` 收尾，11 个 run 落 `OUTPUT_PARSE_DB_ERROR`（57014
statement timeout），**全程无人知道**：autopipe unit 没挂 `OnFailure=`，§10 前沿车道阈值 4 h、
§11 覆盖车道阈值以天计，都构造性够不着小时级的解析失败；重试无上限、无计数。那一次三趟 tick
内自愈；真正要抓的是**不自愈**的那一次（#1781：永久 rc=1，靠人工 grep 才发现）。
`nhms-node27-parse-failure-residency-alert.timer`（每 30 分钟，`:15`/`:45`，
`scripts/node27_parse_failure_residency_alert.py`）补的就是这个探测器。本车道看的是 tick 结束后留下的
失败行；一个**卡住不结束**的 tick 不续期 `updated_at`，被观察集约一个存活界后变空，本车道不会
因为卡死而响——那种情况由 §14（[`download-health-alert.md`](download-health-alert.md)，#3557）报。根因判别 receipt 见
[`../receipts/2026-09-23-issue-2529-parse-timeout-root-cause/README.md`](../receipts/2026-09-23-issue-2529-parse-timeout-root-cause/README.md)。

### 13.1 判据（驻留型，不看单 tick 的 rc）

- **被观察集**：`hydro.hydro_run` 中 `status='failed'`（**任何** `error_code`）、且 `updated_at`
  落在**重试存活界**（默认 6 h）内的行。
- **谁续期 `updated_at`**：autopipe 每 tick 都把 `failed` 的 run 原样重投，`_process_run` 的**第一步**
  就是 register upsert（`scripts/node27_ingest_run.py` 的 `upsert_hydro_run`：`ON CONFLICT DO UPDATE`
  保留 status、写 `updated_at = now()`）——是它、不是解析器在续期。`mark_run_failed` 对已经 `failed`
  的行是空操作（`FAILABLE_RUN_STATUSES` 不含 `failed`），所以 `error_code` 始终是**第一次**失败的码
  （报告里标作 `first_error_code`），之后每次重试的真实错误只在 `autopipe.log` 里。存活界因此只留下
  "仍在被重试"的 run。
- **状态**：`{run_id: {first_observed_failing_at, last_alerted_at}}`（JSON，原子替换，旁边一把
  `fcntl` 锁）。某次观察里不再出现的 run（已 `parsed`，或老出存活界）被删掉；它以后再失败从头计时。
  重试期间 run 不离开 `failed`（register 保留 status、`mark_run_failed` 空操作），直到
  `mark_run_parsed` 把它改成 `parsed`，中间没有别的状态——所以"连续观察都在集合里"就是"一直在失败"。
- **驻留**：`now - first_observed_failing_at >= 阈值`（默认 2 h）。
- **退出码**：存在「从未告警过」或「上次告警已 ≥ 重告间隔（默认 24 h）」的驻留 run → **退 1**
  （这些 run 的 `last_alerted_at` 先写进状态再退出）；否则退 0（报告里照样列出已告警过的驻留 run）；
  配置 / 数据库 / 状态文件错误 → **退 2**（一行带类型码的说明，无 traceback）。另一个实例持锁不超过
  15 分钟 → 退 0，打一行 `tick skipped`（跳过一个 tick 不是告警）；超过 15 分钟 → **退 2**
  （`PARSE_FAILURE_RESIDENCY_LOCK_HELD`，#3576）。持锁的一趟拿到锁后把锁文件的 mtime 写成自己的当前
  时刻，占用时长按它计；15 分钟（900 s）高于 unit 能让一趟存活的最长时间
  （`TimeoutStartSec=300` + 停止阶段 180 s）。这一趟不观察、不读也不写状态文件。
- **不按码过滤、也不拆码**：解析器除了 `OUTPUT_PARSE_*`，还经 `mark_run_failed` 写**裸**
  `OutputParsingError` 码（`RIVQDOWN_NOT_FOUND`、`RIVQDOWN_EMPTY`、`MODEL_RIVER_FILE_MALFORMED` 等，
  见 `workers/output_parser/`）——这些确定性失败恰恰是 #1781 那种永不自愈的形状，按
  `OUTPUT_PARSE_` 前缀过滤会正好把它们漏掉。node-27 上 `status='failed'` 的唯一写入者就是解析器：
  另外能写 `failed` 的一处（`workers/shud_runtime/runtime.py`；SQL orchestration repository
  曾是第二处，已随 R3 #3260 删除）属不连任何活库的计算角色；register 保留
  status、forcing 段不写 `hydro_run`、publish 只写 `published`。所以被观察集不需要码过滤；
  2026-09-23 实测全库 `failed` 只有 2 行、都在存活界外（见 receipt
  [`backlog-probe-all-failed.txt`](../receipts/2026-09-23-issue-2529-parse-timeout-root-cause/backlog-probe-all-failed.txt)），
  放宽后今天不多一封信。`OUTPUT_PARSE_DB_ERROR` 把 57014 / 锁类 / 永久 schema 错误折叠成一个码，
  但重试路径不读 `error_code`，拆码不改变任何行为，本车道也不需要拆。

- **另外两个来源（#2590）**：
  - `source=published_reparse`：已 `published` 的 run 产物被重写后，重解析以**确定性**码失败
    （裸 `OutputParsingError` 码；stderr 里有 traceback、码以 `OUTPUT_PARSE_*` 开头或取不到码，都算
    可能瞬时，照旧 `failed` 并重试）。autopipe 这时写一行
    `ops.ingest_recompute_decline(reason_code='PUBLISHED_REPARSE_FAILED', detail='<CODE>: …')`，
    同一份证据（`init_state_id` + `product_mtime`）不再重试。车道取每个 run **最新**一条这样的 decline：
    `declined_at` 在存活界内、且晚于该 run 的 `parsed_at`。`declined_at` 充当 `updated_at`，报告里的
    `first_error_code` 取 detail 开头的码。run 的状态保持 `published`（#1789 不降级）。
    `declined_at` 不会被续期，所以**只告警一次**：阈值加车道周期（30 min）必须小于存活界，
    `阈值 >= 存活界` 视为配置错误，退 2。周期写在 timer 里，脚本读不到，因此只校验
    `阈值 < 存活界`。
  - 只读角色需要对 `ops.ingest_recompute_decline` 有 SELECT 权限。仓库的
    migration 不授予这一项，部署时要核对：
    `SELECT has_table_privilege('nhms_display_ro','ops.ingest_recompute_decline','SELECT');`
    若缺失，本车道会每个 tick 退 2（`OBSERVATION_FAILED`）。
  - 自 #1993 起本车道不再读 `met.forcing_version`，也没有 `legacy_store_refused` 这一类：写入方不再拒绝
    曾路由到 legacy store 的 forcing 版本，这类 run 与其他 `failed` run 同样被观察、告警、按 `realert` 重告。
  - 同一个 run 在两个来源里同时出现时，按 `failed` 那一行算。

### 13.2 邮件怎么读

告警就是非零退出：unit 挂 `OnFailure=nhms-node27-unit-failure-alert@%n.service`，handler 邮寄
`journalctl -n 30`。stdout/stderr **留在 journal**（没有 `append:`），所以报告就是邮件正文：

```text
parse-failure-residency now=… watched=<N> resident=<R> newly_alerted=<A> already_alerted=<K> threshold=2h realert=24h liveness=6h runbook=…
resident run_id=<run> first_error_code=<第一次失败的码> source=<failed|published_reparse> first_observed=<UTC> residency_h=<h> alert=due
… 至多 10 行 resident …
... and <M> more
```

`alert=due` 是本次触发告警的 run，`alert=within-realert` 是已在重告间隔内告过警、仍在驻留的 run。
`first_error_code` 是该 run **第一次**失败时写下的码（`mark_run_failed` 不改写已 `failed` 的行），
不一定是当前的错误——当前错误看 `autopipe.log`（§13.3 第 1 步）。
退 2 时正文是一行 `PARSE_FAILURE_RESIDENCY_{CONFIG_INVALID|STATE_CORRUPT|OBSERVATION_FAILED|LOCK_HELD} reason=…`。
**退 2 每个 tick 都会发信、不去重**——坏掉的观察者本身就是要人处理的事（与 §11 同一口径）。

### 13.3 处置

退 1（有驻留 run）：

1. 看这些 run **当前**的错误：DB 里的 `error_code` / `error_message` 是第一次失败时写的，之后的重试
   不改写它，所以当前错误要从 `autopipe.log` 里找该 run 最近几趟 tick 的输出：

   ```bash
   grep -n '<run_id>' /home/nwm/autopipe-logs/autopipe.log | tail -20
   ```

   有 run 失败的 tick 不是 quiet tick，完整 summary（含该 run 的 `stage` / `error`）每趟都会写进日志。
   日志按大小轮转（#3224）：这里搜不到更早的重试时，把路径换成
   `$(ls -tr /home/nwm/autopipe-logs/autopipe.log*)`（`.1` 最新 … `.5` 最旧；按时间从旧到新，`tail` 仍落在最新一段）。

   DB 侧（第一次失败的码 + 最近一次被 register 续期的时间）：

   ```sql
   SELECT run_id, error_code AS first_error_code, left(error_message, 200) AS first_error_message,
          updated_at AS last_registered_at
   FROM hydro.hydro_run
   WHERE status = 'failed'
   ORDER BY updated_at DESC;
   ```

2. 看最近几趟 tick 是否一直 `rc=1`、哪一段慢：
   `grep -E 'autopipe: (start|done|phase=)' /home/nwm/autopipe-logs/autopipe.log | tail -30`。
3. 57014（statement timeout）重现时，**在下一次失败的 tick 进行中**抓一份当时的语句 / 锁快照
   （这是 #2529 AC1 "replace-chain 实测耗时" 事后无法复原的那部分证据；只读）：

   ```sql
   SELECT pid, application_name, state, wait_event_type, wait_event,
          now() - query_start AS running_for, left(query, 160) AS query
   FROM pg_stat_activity
   WHERE datname = current_database() AND state <> 'idle'
   ORDER BY query_start;
   ```

   同时对照 retention（`06:36 UTC`）/ compression（`04:25 UTC`）unit 的实际起止：
   `journalctl --user -u nhms-node27-timeseries-retention.service -u nhms-node27-timeseries-compression.service --since '<UTC 起点>' --no-pager`。
4. **不要以调大 `statement_timeout` 结案**——那是掩盖，不是修复（#2529 非目标）。

`source=published_reparse`（#2590）：run 仍是 `published`，前端照常显示旧数据，只是新产物解析不了。

```sql
SELECT d.run_id, d.reason_code, d.detail, d.declined_at, d.init_state_id, d.product_mtime,
       h.status, h.parsed_at
FROM ops.ingest_recompute_decline d
JOIN hydro.hydro_run h USING (run_id)
WHERE d.reason_code = 'PUBLISHED_REPARSE_FAILED'
ORDER BY d.declined_at DESC;
```

处置二选一：

- **修产物**：重新产出 / 修复 `output/*.rivqdown*`。`product_mtime` 一变，decline 就不再匹配，下一 tick 自动重投；
- **强制重试同一份证据**：先确认失败原因已消除（例如解析器已修复），再删掉该行：
  `DELETE FROM ops.ingest_recompute_decline WHERE run_id = '<run_id>' AND reason_code = 'PUBLISHED_REPARSE_FAILED';`
  这一步要用写角色执行，只读 DSN 没有写权限。

`first_error_code=OUTPUT_PARSE_COMPRESSED_CHUNK_BLOCKED`：自 #2690 起，published run 的重解析撞上已压缩 chunk
时同样写 `PUBLISHED_REPARSE_FAILED` decline，由 `published_reparse` 来源覆盖，tick 不再因它 rc=1。处置：
先解压目标 chunk，再用 `--force` 重跑或删掉该 decline 行；decline 以 `(init_state_id, product_mtime)` 为键，
只解压不会让下一 tick 自动重投。解压步骤见 `docs/runbooks/tier-node27-timeseries-storage.md` §4.3.1。
`OUTPUT_PARSE_COMPRESSED_CHUNK_GUARD_FAILED`（守卫自身失败）仍按瞬时码重试。

退 2：`CONFIG_INVALID` → 修 env（见 `infra/env/node27-parse-failure-residency-alert.example`）；
`OBSERVATION_FAILED` → 只读 DSN / 库本身；`STATE_CORRUPT` → 状态文件**不会自动重建**（重建会把所有
驻留计时清零、把一个永久失败再藏一个阈值），先看内容，确认后删掉
`/home/nwm/node27-parse-failure-residency-alert/state.json`，下一 tick 从空状态开始。
`LOCK_HELD` → 有一趟拿着 `<state>.lock` 超过 15 分钟没放（正文里有锁路径和已占用的分钟数），这期间
本车道没有在观察。找出持锁进程：`pgrep -af node27_parse_failure_residency_alert`，多半是一次没结束的
手工运行（被挂起的 shell、没退出的终端）；结束它，下一 tick 自动恢复，不用动状态文件。

**被放弃的历史失败**（不在存活界内，因此**不告警**）：2026-09-23 实测有 2 行
`OUTPUT_PARSE_COMPRESSED_CHUNK_BLOCKED`（也是全库仅有的 2 行 `failed`，任何码），最后触碰于
2026-08-28，7 天内触碰 0 行。清理它们是运维动作，
不是告警。先查 autopipe 为什么不再重投——#1781 的 decline 记录会让同一产物（`init_state_id` +
`product_mtime`）不再重试：

```sql
SELECT h.run_id, h.error_code, h.updated_at, d.reason_code, d.init_state_id, d.product_mtime
FROM hydro.hydro_run h
LEFT JOIN ops.ingest_recompute_decline d ON d.run_id = h.run_id
WHERE h.status = 'failed'
  AND h.updated_at <= now() - interval '6 hours';
```

有 decline 记录 = 已被 autopipe 记账（产物一旦被重写即自动重投）；要真正清出 `failed` 集合，是按该
run 的处置决定重新产出 / 重新解析，或按业务口径将其 supersede（autopipe 对 `superseded` 无条件跳过）。
没有 decline 记录却不再被触碰的 run，按 §13.3 第 1–2 步查原因。

**认领的盲区**：一趟 tick 挂住超过存活界（6 h）时，它的失败会老出被观察集——那个形状归 §10 的 4 h
前沿停摆车道。其二是重算路径：已 `published` 的 run 产物被同 run_id 重写后，若重新解析失败，
`mark_run_failed` 对 `published` 不生效。确定性码的情况自 #2590 起由 `published_reparse` 来源覆盖。
可能瞬时的码仍然是重试加 rc=1；`OUTPUT_PARSE_COMPRESSED_CHUNK_BLOCKED` 自 #2690 起按确定性码处理，见上文。

### 13.4 阈值旋钮

全部可选，写在 `infra/env/node27-parse-failure-residency-alert.env`（0600；unit 以 `-` 前缀读取，
文件不存在即全默认），CLI 同名参数优先：

| env | CLI | 默认 | 约束 |
|---|---|---|---|
| `NHMS_PARSE_RESIDENCY_THRESHOLD_HOURS` | `--threshold-hours` | 2 | ≥ 0 且 < 存活界；0 = 每个被观察 run 立即驻留（仅 live receipt 用） |
| `NHMS_PARSE_RESIDENCY_REALERT_HOURS` | `--realert-hours` | 24 | > 0 |
| `NHMS_PARSE_RESIDENCY_RETRY_LIVENESS_HOURS` | `--retry-liveness-hours` | 6 | > 0 |
| `NHMS_PARSE_RESIDENCY_REPORT_RUNS` | `--report-runs` | 10 | 1..20（邮件正文要装进 30 行 journal 尾巴） |
| `NHMS_PARSE_RESIDENCY_STATE_PATH` | `--state-path` | `/home/nwm/node27-parse-failure-residency-alert/state.json` | 绝对路径；锁文件为 `<path>.lock` |

### 13.5 安装

DSN 用只读角色 **`nhms_display_ro`**（对 `hydro.hydro_run` 只有 `SELECT`），直接复用 §10 的
`infra/env/node27-frontier-alert.env`（同一份密钥，0600 契约由 §10 的 wrapper 每 30 分钟校验）。
本车道自己的 env 文件（`infra/env/node27-parse-failure-residency-alert.env`）可选，不存在即全默认。

**现状：node-27 上已启用（2026-12-08，#3593）。** 这条车道在 #2529 合并时没有随 PR 启用，之后也一直
没装；2026-12-08 按下面的步骤装上并启用。
重装（换机、重建用户环境）照同样的顺序做：

```bash
ssh -p 32099 nwm@210.77.77.27
cd /home/nwm/NWM
# 1. 先用临时 state 路径手工跑一趟（不碰生产 state、不经 unit，所以不会发信）
mkdir -p /home/nwm/tmp/residency-trial
( set -a; . infra/env/node27-frontier-alert.env; set +a
  PYTHONPATH=/home/nwm/NWM .venv/bin/python scripts/node27_parse_failure_residency_alert.py \
    --state-path /home/nwm/tmp/residency-trial/state.json; echo "rc=$?" )
rm -rf /home/nwm/tmp/residency-trial
# 2. 装 unit，只启用 timer
install -m 644 infra/systemd/nhms-node27-parse-failure-residency-alert.service ~/.config/systemd/user/
install -m 644 infra/systemd/nhms-node27-parse-failure-residency-alert.timer   ~/.config/systemd/user/
systemctl --user daemon-reload
systemd-analyze --user verify nhms-node27-parse-failure-residency-alert.service
systemctl --user enable --now nhms-node27-parse-failure-residency-alert.timer
systemctl --user list-timers 'nhms-node27-parse-failure-residency-alert.timer' --no-pager
# 3. 第一个 :15 / :45 tick 之后
journalctl --user -u nhms-node27-parse-failure-residency-alert.service -n 30 --no-pager
ls -la /home/nwm/node27-parse-failure-residency-alert/     # state.json 与 state.json.lock 由第一趟创建
```

- **不要用 `systemctl --user start …service` 做冒烟**：那一趟用生产 state，rc=1（有驻留）或 rc=2 时会经
  `OnFailure=` 发真实告警邮件。试跑一律用第 1 步的临时 `--state-path`。
- 第 1 步的 rc：0 = 没有到期的驻留；1 = 有（启用后第一个 tick 就会发信，属预期）；2 = 配置 / 数据库 / state
  错误，先修好再启用。
- 每日资源治理审计（`scripts/node27_resource_governance.py`）把本车道的 service 与 timer 列在期望清单里：
  unit 未加载（`LoadState` 不是 `loaded`：`not-found` / `masked` / `bad-setting` / `error`）出
  critical `SYSTEMD_UNIT_NOT_LOADED`，timer 已加载但 `UnitFileState` 不是 `enabled` 出 critical
  `SYSTEMD_TIMER_NOT_ENABLED`；审计非零退出并经 `OnFailure=` 每天发信，直到修好（#3593）。

手工在 shell 里跑与 unit 同口径：

```bash
cd /home/nwm/NWM
set -a; . infra/env/node27-frontier-alert.env; set +a
PYTHONPATH=/home/nwm/NWM .venv/bin/python scripts/node27_parse_failure_residency_alert.py; echo "rc=$?"
```

这条命令用生产 env，也就用生产的状态文件和同一把锁：它在跑的时候 timer 的那一趟会被跳过，
**挂着不结束超过 15 分钟，之后每个 tick 都以 `LOCK_HELD` 退 2 并发信**，直到它退出。不要把它留在
挂起的 shell 里；只想试跑时用 `--state-path` 指到临时目录下的一个文件（绝对路径）。
