# Scheduler DB-Free Typed Reasons Runbook

适用范围：计算角色的 production scheduler（主机与角色见
[`w2-w3-compute-topology.md`](w2-w3-compute-topology.md#1-主机与角色) §1）。自 #3255（R2b）起它只有
DB-free 一种模式，与 `NHMS_SCHEDULER_DB_FREE_REQUIRED` 的取值无关（该变量
不再是模式开关，只是 run manifest 与 Slurm 作业 env 的 job-env 契约，模板里
保留为 `true`）；state / registry / journal / state-index 全部走 file backend。计算角色不连任何活 DB，所有判定证据只
存在于 pass evidence JSON 与 file state-index 里，因此 typed reason 是唯一
可靠的分诊入口。

本文按 typed reason 组织：每节写清"这个字符串是什么意思"、"哪几类现场会
产生它"、"证据里怎么把它们区分开"、"该怎么处置"。判定行为本身由 §8 gate
（`services/orchestrator/scheduler_generation_gate.py`）决定，本文不改变
任何判定，只解释它。

typed reason 出现在两个位置，含义相同：

- 候选级：pass evidence 的 `candidates[].reason` /
  `blocked_candidates[].reason` 与对应的 `state_evidence`。
- 排队级：被 §8.6 backfill 发出的 predecessor 一律在 successor 的
  `state_evidence.predecessor_backfill.summary.records[]` 里留下一条发射
  记录——它自己被门放行时是 `status=emitted`（并进 `candidates[]`），被自己
  那道门拦下时是 `status=blocked`（并以自己的 typed reason 进
  `blocked_candidates[]`）。`status=skipped` 表示门根本没跑（见"处置"第 1 步）。
  例外（#3620）：带 `blocked_by: state_decision` 的 `status=blocked` 记录**不是**被门拦下——门已放行，
  拦下它的是 predecessor 自己的状态决策（典型是 `permanent_failure_guard`）；它同样进
  `blocked_candidates[]`，`reason` 是那个决策的 reason。

## `state_snapshot_index_prior_checkpoint_missing_after_history`

### 含义

候选 cycle T 需要严格 warm start：它必须消费"上一 cycle（T − lead_hours）
产出的、同 generation 的 state checkpoint"。这个 typed reason 表示

1. generation-aware transition matrix 判定为 `block_predecessor_pending`，
   并且
2. state snapshot index 里**没有**位于精确 predecessor identity key 上的
   条目（"存在但不可用"是另外几个 typed reason：`usable_flag=false` 走
   `state_snapshot_index_checkpoint_unusable`，checksum / lineage 不匹配、
   对象读不出来各有自己的 reason，都在到达本 reason 之前就返回了）。

gate 因此 fail-closed：不提交、不冷启、不"就近凑一个" state。`failure`
块固定为 `retryable=True, permanent=False`——它描述的是"缺数据"，不是
"代码坏了"。

前置条件：本 typed reason 只在**非严格** warm-start 模式下出现。若
`NHMS_REQUIRE_FORECAST_WARM_START=true`（或候选 cycle 已越过
`NHMS_FORECAST_WARM_START_REQUIRED_FROM`），gate 在更早一步短路直接返回精确
warm-start 证据，reason 视具体失败而定
（`state_snapshot_index_exact_checkpoint_missing` /
`state_snapshot_index_checkpoint_unusable` /
`state_snapshot_index_object_missing` / lineage 与 checksum 不匹配一类），
下文的 operator signal 字段一个都不会出现。

对应的 evidence 形状（节选；这份是"缺口 ≥2 格"的现场——注意
`history_exists` 为 `true` 却仍然需要人工介入）：

```json
{
  "status": "blocked",
  "reason": "state_snapshot_index_prior_checkpoint_missing_after_history",
  "mode": "db_free_state_continuity",
  "required_prior_cycle_time": "2026-05-21T00:00:00Z",
  "required_prior_cycle_id": "gfs_2026052100",
  "continuity_policy": {"decision": "block_or_backfill_prior_cycle"},
  "state_history": {
    "history_exists": true,
    "latest_usable_state": {"valid_time": "2026-05-20T12:00:00Z"}
  },
  "self_heal_expected": false,
  "operator_action_required": true,
  "operator_action": "backfill_predecessor_state",
  "runbook": "docs/runbooks/scheduler-dbfree-typed-reasons.md",
  "self_heal_probe": {
    "ready": false,
    "reason": "state_snapshot_index_exact_checkpoint_missing"
  },
  "failure": {"retryable": true, "permanent": false}
}
```

### 两类群体：会自愈的 vs 不会自愈的

同一个 typed reason 覆盖两类完全不同的现场，处置相反。**判别标准是"被发出的
那个 §8.6 predecessor（cycle = T − lead_hours）自己的精确 warm-start 验证会不会
全量通过"**，不是 `history_exists`，也不是 `latest_usable_state.valid_time`
是否相等——gate 直接复用 provider 的
`strict_warm_start_evidence(valid_time=required_prior_cycle_time, …)`（即
predecessor 自己那道门要跑的同一次验证）并要求 `ready=true`，因此 identity、
generation/lineage、`usable_flag`、state 对象存在性与内容校验全部计入。
§8.6 每个 pass 只后退一级，只有被发出的那个 predecessor 自己能被放行时，单级
backfill 才能闭合缺口：

|  | 探测 `ready=true` | 探测 `ready=false` |
|---|---|---|
| 几何 | `valid_time == T − lead_hours` 上有当代、`usable_flag=true`、lineage 相符、对象在位且 checksum 正确的 checkpoint——那正是被发出的 predecessor cycle 自己的 warm-start 入参，它跑完就会产出 T 需要的那一格 | 缺口 ≥2 格（最新可用 state 早于 T − lead_hours，此时 `history_exists` 仍是 `true`）、完全没有严格早于 T 的可用 checkpoint（`history_exists=false`）、该格上坐着**旧 generation** 条目、或条目在但 state 对象丢失/读不出/checksum 不符 |
| §8.6 backfill 结局 | 发出的 predecessor 自己的 warm start 已就绪，被它自己那道 §8 门放行并进入本 pass 的 `candidates[]`（`status=emitted`；真实门端到端已钉在 `tests/test_scheduler_backfill_predecessor.py::test_emitted_predecessor_admitted_when_self_heal_expected`），跑完落地后缺口闭合 | 发出的 predecessor 自身**通常**再次被 gate 拦下（typed reason 视失败面而定：缺口几何下是**同一个** reason，错代/对象丢失下是 `state_snapshot_index_*` 的对应 reason），逐级后退不落地；**例外见表下"declared-cutover 边界"**——该边界上 predecessor 反而被放行 |
| 是否自愈 | 是——等 predecessor cycle 跑完即可，**前提是 §8.6 本 pass 真的把 predecessor 发出去了**（发射记录校验见表下） | 否——不做人工干预会永远 defer；**典型例外**是 declared-cutover 边界（见表下），那里 predecessor 本 pass 已被发出，等它落地即可（原则上任何让 predecessor 落在 matrix admit 分支的几何都会产生同样的保守假阳性——判据以发射记录 `status` 为准，不以分支名为准） |
| evidence 信号 | `self_heal_expected=true`、`operator_action_required=false`、`self_heal_probe={"ready": true, "reason": null}`；不带 `operator_action` / `runbook` | `self_heal_expected=false`、`operator_action_required=true`、`operator_action="backfill_predecessor_state"`、`runbook` 指向本文、`self_heal_probe.reason` 给出被判死的具体原因 |

分诊的第一跳是 `operator_action_required`，不必再自己解析 `state_history`；
两个字段是上面那次 probe 的直接派生（`self_heal_expected` 等于
`self_heal_probe.ready`，`operator_action_required` 是它的取反）。
`self_heal_probe.reason` 只作解释用，不参与判定。任何验证短缺（条目缺失、
错代、对象丢失、evidence 畸形）一律取 `false`，即倒向"需要人工介入"，
绝不倒向"会自愈"。

**declared-cutover 边界：`operator_action_required=true` 的已知假阳性（安全方向）**。
当 `required_prior_cycle_time == declaration.effective_cycle_utc`——即 T 是
cutover 之后的第一个 successor，被发出的 predecessor 正好坐在声明的生效
cycle 上——probe 仍然读 `ready=false`（那一格上确实没有当代 checkpoint，也不
该有：cutover 那一 cycle 本来就是冷启的），于是 successor 的
`operator_action_required` 为 `true`；但该 predecessor 自己那道 §8 门走的是
transition matrix 的 `cold_declared_cutover` 分支，**被放行**（其
`state_evidence.predecessor_backfill_gate.mode = db_free_cold_declared_cutover`，
successor 的发射记录为 `status=emitted`，且它进了本 pass 的 `candidates[]`）。
这是设计上的保守取值——signal 只探 warm-start 那一格，不复算 transition
matrix，倒向"需要人工介入"而不是"会自愈"。**运维影响**：这时按布尔手工调度
`required_prior_cycle_id` 会重复触发同一个本 pass 已经发出去的 cycle。因此下面
的两步分诊对 `true` 分支同样必须做完（真实门端到端已钉在
`tests/test_scheduler_backfill_predecessor.py::test_cutover_boundary_predecessor_admitted_despite_operator_action_flag`）。

**但只有这个布尔不足以停手**：它只回答"state 那一格齐不齐"，不回答"§8.6
本 pass 到底有没有把 predecessor 发出去"——两者互相独立（raw manifest 未就
绪时 §8.6 根本不发，state 却可能完好）。要按"会自愈"停手，还必须在**同一条
successor 记录**的 `state_evidence.predecessor_backfill.summary.records[]` 里
找到该 predecessor 的发射记录（按 `predecessor_cycle_time` 时间戳比对），且其
`status` ∈ {`emitted`, `blocked`}——即 §8 gate 真的对 predecessor 执行过。
注意：`predecessor_model_not_available` /
`predecessor_candidate_construction_failed` / `predecessor_gate_failed` 三类
记录**不带** `predecessor_cycle_time`（后两类连 predecessor 身份都不带）——按
时间戳比对会误读成"记录缺席"。每个 blocked successor 的 `records[]` 恒为单条，
直接读那唯一一条的 `reason` 即可；判 cap 截断前必须先确认其他 successor 的
`pass_totals.truncated` 存在。
不满足时缺口**不会**自己闭合，且要修的东西也不是 state：

- `status=skipped` 且 `reason` 为 `predecessor_raw_manifest_not_ready` /
  `predecessor_raw_manifest_env_unwired` → 修 predecessor cycle 的 raw
  manifest（或补上 `NHMS_SCHEDULER_NFS_RAW_MANIFEST_*` env 接线），不是补
  state。
- `status=skipped` 且 `reason=predecessor_model_not_available` → 该 model 本
  pass 不在 registry 可用集里，修模型可用性。
- `status=skipped` 且 `reason` 为 `predecessor_candidate_construction_failed` /
  `predecessor_gate_failed` → 是构造/门执行本身出错，按 pass 日志排查，别当
  数据缺口处置。
- `records[]` **完全为空** → 才考虑本 pass 的发射撞到 256 条上限被截断；且
  只有在其他 successor 的 `summary.pass_totals` 里确实出现 `truncated` 之后
  才能这么判（截断记录不挂在任何 successor 上），确认后先降 pending 规模或
  分批。`records[]` 里有记录但按 `predecessor_cycle_time` 比对不上，**不是**
  缺席——上面那三类无时间戳 reason 就长这样，直接读那条记录的 `reason`。
- `status=skipped` 且 `reason=predecessor_already_present` → predecessor 已在
  本 pass 的列表里：落在 `candidates[]` 是良性的（它这轮就跑），落在
  `blocked_candidates[]` 则要对**它那条记录**再走一遍本节分诊。
- `status=skipped` 且 `reason=predecessor_backfill_active_pipeline` → 上一轮
  pipeline 还在飞，良性，等下一个自然 pass。
- `status=blocked` 且带 `blocked_by=state_decision`（#3620）→ §8 gate 对 predecessor 是放行的，
  拦下它的是它自己的状态决策（永久失败闸 `permanent_failure_guard`、取消后待人工 retry、
  retry 上限等）。这**不是**"会自愈"的证据，也不是 state 缺口：去读 predecessor 自己在
  `blocked_candidates[]` 的那一行（带 `predecessor_backfill_marker`）或 `list-operator-actions`，
  按 [`failed-basin-retry.md`](failed-basin-retry.md) 处置。上文"`status` ∈ {`emitted`, `blocked`}
  即可停手"里的 `blocked` 只指**不带** `blocked_by` 的记录。
- `status=skipped` 且 `reason=predecessor_manual_retry_not_emittable`（#3620）→ predecessor 已被标记
  manual retry，但它已滑出窗口，§8.6 不携带 manual retry，本 pass 不发它、它也没有自己的行。
  缺口不会自己闭合；出窗后没有受支持的放行办法（已知缺口 #3612，处置见
  [`failed-basin-retry.md`](failed-basin-retry.md) 的 Known gap 一条）。
- `status=skipped` 且 `reason=predecessor_state_decision_failed`（#3620）→ 读取 predecessor 的状态
  决策时出错，predecessor 未发；按 pass 日志排查，别当数据缺口处置。

**发射可行性布尔 `predecessor_emission_blocked`（#1543）**：上面这张分支表的结论
由 scheduler 直接写成 successor `state_evidence` 顶层布尔。本 successor 的任一
`skipped` / `truncated` 发射记录不属于瞬时类，即为 `true`；瞬时类只有
`predecessor_already_present`、`predecessor_backfill_active_pipeline`、
`predecessor_raw_manifest_env_unwired`（配置问题，另有每 pass 一条 warning），以及
successor `cycle_time` 早于记录 `cutover_valid_time` 的 lineage scoped-out 记录。其余
一律为 `true`（`predecessor_raw_manifest_not_ready`、`predecessor_model_not_available`、
`predecessor_emission_cap_reached` 截断、`predecessor_candidate_construction_failed`、
`predecessor_gate_failed`、`predecessor_manual_retry_not_emittable`、
`predecessor_state_decision_failed`、successor 不早于 cutover 的 scoped-out，以及今后新增的 skip
臂），方向是倒向升级。`status=blocked` 记录（含 `blocked_by=state_decision`）不参与这个布尔。全部记录为 `emitted` 或瞬时 skip 时为 `false`；本 successor 没有
任何发射记录时**不写**该键。cap 截断记录会挂到每个被它截断的 successor 上，所以被截断的
successor 自己也带 `true`；**挂上去的那一份只带标量 `successor_candidate_id`（它自己）**，
不带整张列表（r1 c-02 的 per-successor 投影）。完整列表只存在于 `_build_candidates` 的局部
变量里（`scheduler_candidates.py:1235`，`:1251-1254` 归组后即丢弃），**从不序列化**；要还原
被截断的 successor 全集，扫 blocked 条目里 `status == "truncated"` 的投影记录即可，逐字节等价。它与 `operator_action_required`
正交：`operator_action_required=false` 且 `predecessor_emission_blocked=true` 就是下面
"另一类 stall"。

**summarized pass 的例外**：当 pass evidence 的 `limit.candidate_lists` 为
`summarized` 或 `dropped` 时，`predecessor_backfill.summary` 的 records 已被丢掉，但
bounded 摘要（`scheduler_evidence_payload.py` 的
`_BOUNDED_CANDIDATE_STATE_EVIDENCE_KEYS`）保留 `operator_action_required` 与
`predecessor_emission_blocked` 两个布尔（`false` 值也保留）。读两个布尔即可分诊；键
缺席（旧 evidence 或无发射记录）时仍要去找未摘要的完整证据再判。

**单级语义（重要）**：这组字段只回答"**本条记录所属候选**的单级 backfill 会不
会闭合它自己的缺口"，不描述整条 backfill 链。因此：

- 运维分诊只读**被发现的 successor**（主循环 discover 出来的那个 cycle T）
  的记录。
- 被 §8.6 发出的 predecessor 落进 `blocked_candidates[]` 的那条记录同样带这组
  字段，语义同样是单级的：在缺口 ≥2 格的链里，predecessor 自己的上一格可能
  是在位的，于是**它那条记录会显示 `self_heal_expected=true`**——那只说明"再
  发一次 backfill 能救 predecessor 自己"，**不构成整条链已收敛的证据**。链是否
  卡住只看 successor 的 `operator_action_required`。
- 若被发出的 predecessor 撞上 declaration 级或 wrong-generation 一类的 block
  （transition 决策 `block_declaration_missing` / `block_wrong_generation`
  等，落到 `reason` 上是 `registry_cutover_declaration_missing` /
  `registry_cutover_declaration_stale` /
  `state_snapshot_index_generation_mismatch` 一类——运维要 grep 的是后者），
  它那条记录**完全没有**这组字段：这组字段只挂在本 typed reason 上。这同样
  是永久 stall 信号，别把"字段缺席"读成"会自愈"。

注意：`operator_action_required=true` 不等于"系统坏了"。fail-closed 是
正确行为——它拒绝用错误 generation 或错误时刻的 state 静默启动一次
forecast。它只是说明**缺口不会自己长回来**。

### §8.6 stall 的识别特征

当 `operator_action_required=true` 的候选留在生产里，连续几个 scheduler
pass 会呈现这组稳定特征（这是"卡住"而不是"正在收敛"的判据）：

- successor cycle T 每 pass 都以该 typed reason 落 `blocked_candidates[]`，
  且从不变成 permanent failure。（`counts.submitted_count` 是**整个 pass**
  的聚合计数，不是这个候选的字段；它为 0 只说明本 pass 一个都没提交，
  别拿它当该候选的 per-candidate 证据。）
- 每个 pass 的 `state_evidence.predecessor_backfill.summary` 里都多一条
  `status=blocked` 的 predecessor 发射记录，`reason` 与 successor 完全
  相同，`predecessor_cycle_time` 与 `required_prior_cycle_time` 指向同一时刻
  （注意两者由不同 formatter 序列化，写法可能是 `+00:00` 与 `Z` 之别，
  **按时间戳比对，不要按字符串比对**）。
- successor 那条记录的 `operator_action_required` 连续多个 pass 恒为 `true`，
  且 `self_heal_probe.reason` 不变——**并且**同 pass 的发射记录是
  `status=blocked`（不带 `blocked_by`）：两者同时成立才是"再退一级也没用"的证据。发射记录为
  `status=emitted` 时不是 stall（典型是上面的 declared-cutover 边界，
  predecessor 已被放行、正在跑）。连续多个 pass 都是 `status=emitted` 而
  `state_history.latest_usable_state.valid_time` 始终不动 ⇒ 问题在 predecessor
  的执行/发布侧（Slurm 提交、SHUD 运行或 state 发布链路），不是 state 缺口，
  按对应链路排查而非补 state。
  **不要**去读被发出的 predecessor 那条记录来判断链是否收敛：那组字段是单级
  语义（见上节），缺口 ≥2 格时它可能显示 `self_heal_expected=true`。
- successor 的 `state_history.latest_usable_state.valid_time` 在多个 pass
  之间纹丝不动：没有任何新 checkpoint 进入 index，说明没有任何一环在推进。
  **不要**拿 `history_exists` 当 stall 判据——缺口 ≥2 格的 stall 里它一直是
  `true`；也**不要**拿 `latest_usable_state.valid_time == required_prior_cycle_time`
  当收敛判据——错代条目或对象丢失时它同样相等。可靠特征是连续 pass 上的
  `operator_action_required=true`。

反例（不要按本节处置）：successor 的 `predecessor_emission_blocked=true`（或
records 在场时是 `status=skipped` 的 `predecessor_raw_manifest_env_unwired` /
`predecessor_backfill_active_pipeline` / `predecessor_already_present` 这类瞬时
skip），说明 §8 gate 根本没对 predecessor 执行，问题在 raw manifest / 模型可用性 /
在途 pipeline / 发射本身，不是 state 缺口——逐 reason 的处置见"处置"第 1 步的分支
表。该布尔在 summarized pass 上也保留，不再依赖摘要后消失的
`predecessor_backfill.summary`。

**另一类 stall：`operator_action_required=false` 也会卡住。** state 那一格是
齐的，但 §8.6 每个 pass 都因上面那些 `skipped` 原因（典型是 raw manifest 长
期 not-ready，或 env 未接线）发不出 predecessor，于是 successor 每 pass 照样
blocked 且永不推进。识别特征：连续多个 pass 上 `operator_action_required`
恒为 `false`、`self_heal_probe.ready=true`，而 `predecessor_backfill.summary`
里同一个 `predecessor_cycle_time` 的记录始终是 `status=skipped`（或该
predecessor 始终没有记录）。这类 stall **不能**用补 state 解决。

### 处置

1. **确认群体**（两个布尔一起读，缺一不可）。取**被发现的 successor** 候选的
   `state_evidence`，同时读 `operator_action_required` 与
   `predecessor_emission_blocked`：`predecessor_emission_blocked=true` 时，无论
   `operator_action_required` 是什么，缺口都**不会**自己闭合，先按下面第二步的分支表修
   发射侧；两者都为 `false` 才是"会自愈"，等下一个自然 pass。下面两步是布尔背后的
   记录级核对（记录在场时用来定位具体 reason）：
   - 一、读 `operator_action_required`。为 `true` **也不能直接动手**：先做
     第二步核对发射记录——`status=emitted` 说明 §8.6 本 pass 已经把 predecessor
     发出去且它被自己那道门放行了（典型是 declared-cutover 边界上的假阳性），
     此时**不要**手工调度它，等它跑完落地即可；但连续多个 pass 都是
     `status=emitted` 而 `state_history.latest_usable_state.valid_time` 始终
     不动 ⇒ 问题在 predecessor 的执行/发布侧（Slurm 提交、SHUD 运行或 state
     发布链路），不是 state 缺口，按对应链路排查而非补 state。只有
     `status=blocked`（不带 `blocked_by`；或非 transient 的 skip）才继续进第 2 步定位缺格。为 `false`
     说明 gate 已用 predecessor 自己那道门的全量验证探测过
     （`self_heal_probe.ready=true`），被发出的 predecessor 的 warm start 已
     就绪——但先别停手。
   - 二、在同一份 `state_evidence` 的
     `predecessor_backfill.summary.records[]` 里核对该 predecessor 的发射
     记录：`status` ∈ {`emitted`, `blocked`}（`blocked` 须**不带** `blocked_by`；带
     `blocked_by=state_decision` 的按上一节新增分支处置）才说明 §8.6 真的把它推给了 gate，
     这时才可以停手等下一个自然 pass（此时任何手工补 state 都是在制造错误
     lineage）。`status=skipped`（`predecessor_raw_manifest_not_ready` /
     `predecessor_model_not_available` 等）或 `records[]` **为空**时，缺口
     不会自己闭合，但要修的是 raw manifest / 模型可用性 / 发射上限，**不是**
     补 state——按上一节"只有这个布尔不足以停手"的分支表处置，别进第 4 步。
     空 `records[]` 只有在其他 successor 的 `summary.pass_totals` 里确认了
     `truncated` 之后才可判为 cap 截断；而按 `predecessor_cycle_time` 比对不
     上的记录是**在场但对不上**（`predecessor_model_not_available` /
     `predecessor_candidate_construction_failed` / `predecessor_gate_failed`
     不带时间戳），不是缺席——`records[]` 恒为单条，直接读它的 `reason`。
   - 若本 pass evidence 是 `limit.candidate_lists=summarized` / `dropped` 的
     摘要，records 已被丢掉，第二步做不了：先取未摘要的完整证据再判，不要只
     凭布尔停手。
2. **定位缺哪一格**。为 `true` 时读 `required_prior_cycle_id` /
   `required_prior_cycle_time` 与 `registry_cutover_transition.generation`
   —— 这三个值唯一确定了需要补的 state identity（source、cycle、
   lead_hours、generation）。
3. **看 `self_heal_probe.reason` 定性**——省掉自己翻 index 的一步。注意口径：
   它是 **provider 级**的 reason，即
   `strict_warm_start_evidence(valid_time=required_prior_cycle_time, …)` 这一
   次查找的失败原因，**不是**被发出的 predecessor 那条 blocked 记录上的
   `reason`。两者可以不同：predecessor 自己那道门要先过 §8 transition
   matrix，可能在到达 provider 之前就以别的 typed reason 拦下（例如 probe 给
   `state_snapshot_index_model_package_checksum_mismatch`，而 predecessor 落
   `blocked_candidates[]` 时带的是 `state_snapshot_index_generation_mismatch`
   或 `registry_cutover_declaration_missing`）。**不要**拿 probe 字符串去 grep
   `blocked_candidates[].reason`，那会漏。各 reason 的含义：
   `state_snapshot_index_exact_checkpoint_missing` = 该 identity 压根不在
   index 里（走第 4 步补 state）；`*_model_package_checksum_mismatch` /
   `*_cycle_id_mismatch` / `*_lead_hours_mismatch` = 该格坐着**错代或错
   lineage** 的条目；`*_checkpoint_unusable` = 条目在但 `usable_flag=false`；
   `state_snapshot_index_object_missing` / `*_object_unreadable` /
   `*_object_checksum_mismatch` = index 条目在但 state 对象丢了/坏了。
   后三类不是"缺一格"，别用第 4 步的补 state 方式绕过——先修 index 条目或
   对象本身。必要时对照 `NHMS_SCHEDULER_STATE_INDEX` 指向的 state snapshot
   index 复核。
4. **补齐 predecessor state**。让 `required_prior_cycle_id` 那个 cycle 真
   正跑一次并把产出的 state checkpoint 发布进 state snapshot index
   （正常途径是调度该 cycle 的完整 chain，而不是手写 index 条目）。这是
   `operator_action="backfill_predecessor_state"` 指的动作。**手工调度前再确认
   一次**：`predecessor_backfill.summary.records[]` 里没有该 predecessor 的
   `status=emitted` 记录（有就说明本 pass 已经调度过同一个 cycle，重复触发是
   多余的）。
5. **不要**用降低约束的方式"解决"它：
   - `NHMS_REQUIRE_FORECAST_WARM_START=false` **不会**放行——§8 gate 独立
     于该 env，env 只能弱化 warm-start 提示，不能承认缺失的 predecessor。
   - 不要手工往 state index 塞一个别的 cycle 的 checkpoint 冒充
     predecessor：identity key（cycle_id + lead_hours + generation）会被
     校验，塞错只会把 typed reason 换成 wrong-generation 一类，且污染
     lineage。
6. **验证收敛**。补齐后的下一个自然 pass，**successor** 的
   `operator_action_required` 应翻为 `false`（`self_heal_probe.ready=true`），
   或直接进入 warm continue 被提交；同时 `predecessor_backfill.summary` 里该
   predecessor 的记录应从 `status=blocked`（不带 `blocked_by`）变为 `status=emitted`（它被自己那
   道门放行进了 `candidates[]`）——**两者都要看**：只翻布尔而记录仍是
   `skipped`，说明卡在发射侧而不是 state 侧。缺口原本 ≥2 格时，每补一格只前进一格，需要按上述
   判据逐 pass 复核直到 successor 的 `operator_action_required` 翻转——中途
   predecessor 记录上出现的 `self_heal_expected=true` 不算收敛（单级语义）。

### 边界说明

- 上述 operator signal 字段只出现在 §8 路径发出的 blocked evidence 上
  （即带 `registry_cutover_transition` 的那份）。pre-§8 的 legacy 路径
  （state index 不可信、无 declaration 且候选无 `package_checksum` 时走
  的那条）在 `history_exists=false` 几何下返回 passthrough，根本不发这份
  blocked evidence，所以那里没有也不需要这组字段。
- 但 legacy 路径在 `history_exists=true` 时**同样会发出这个 typed
  reason**，且那份 evidence 里没有 operator signal 字段。**字段缺席不等于
  "会自愈"**：遇到不带 `registry_cutover_transition` / 不带
  `operator_action_required` 的该 reason，退回人工判据——去 index 里核
  `required_prior_cycle_time` 那一格，且必须把 §8 probe 做的四件事都做完：
  identity（cycle_id + lead_hours）、`model_package_checksum` 属于当代
  generation、`usable_flag=true`、state 对象存在且 checksum 相符。只比
  `latest_usable_state.valid_time` 是不够的。
- 判据不只看 `valid_time`：该格上坐着**错误 generation** 的 checkpoint 时，
  successor 自己的精确查找发生在 `valid_time == T`（不是该格），因此**并不会**
  被改判成 wrong-generation 一类 reason——它照样落在本 reason 上（只有当错代
  条目坐在 `valid_time == T`——successor 自己那一格——matrix 才判
  wrong-generation；坐在 `T − lead` 上的错代条目**永远不会**改道 successor 的
  typed reason，无论 index 里有没有别的当代 history，本节都适用）。真正兜住
  这一类的是判据本身：probe 会跑完 generation/lineage 与对象校验，
  `self_heal_probe.reason` 会点名具体失败（如
  `state_snapshot_index_model_package_checksum_mismatch`、
  `state_snapshot_index_object_missing`），`operator_action_required` 因此
  仍为 `true`。
- 跨 pass 的 no-progress circuit 已由 #1118 落地，但**只观测**：同一主体连续
  `NHMS_SCHEDULER_NO_PROGRESS_CIRCUIT_PASSES`（默认 3）个完整 pass 报同一理由时，
  只在 pass evidence 写 `no_progress_circuit` 块并打一条 WARNING，不改调度、不停重试；
  对外出口是停摆探针（`production-ops/stuck-detection.md` §6.1 / §6.2）。上面的
  stall 识别特征仍需人工按 pass evidence 判读。

## `journal_predecessor_identity_quarantine_breaker_engaged`

### 含义

§8.7 journal predecessor identity quarantine（#1107）会把"journal 记录的
`init_state_id` 与 T 的期望 predecessor token 同 base key、异 lineage 后缀"的
completed-skip 降级为 `retry_journal_predecessor_identity_mismatch` 重跑。这个
reason 表示该重跑已被证明**不收敛**：同一 cycle+model 上**已有一次 quarantine
重跑**回来仍记录同一个 stale token。计数口径 = journal 里 terminal cohort **master** 行中，
`journal_predecessor_quarantine_rerun_model_ids`（提交预留时按 basin decision
落下的 provenance 戳）含本 model **且**记录了该 token 的那些；reconcile 复制到
per-model terminal 行的那份不计，所以一次 submission 的 master+terminal 算 1。
首犯那一次不进计数——调用方自己那次 positive mismatch 就是它的证据——所以阈值
是"带戳计数 ≥1"。

**master 的"完成"口径（#1562）**：aggregate terminal success（`succeeded` /
`complete` / `published`）的 master 恒计——它不需要 `candidate_projections`，
legacy 无投影行照旧。`partially_failed` 的 cohort master **只对本 model 计**：
仅当它的 bounded `candidate_projections`（journal 最多保留 256 条）里出现该
exact `model_id` 且 `array_task_outcome="succeeded"` 时，才把这次 submission
计为该 model 的一次失败收敛尝试——同一 cohort 里别的 basin 任务失败不影响它。
该 model 自己的投影是 `failed`、缺失、畸形、截断、或在 256 条边界之后看不到
（fail toward liveness：投影不可见就**下数到 0**，断路器保持断开，宁可再跑一次
重跑也不要错误 fail-stop），该行对本 model 计 0。**不带戳的 master 一律不计**：
`retry_terminal_run_manifest_missing` / `retry_missing_forecast_output` 这类与
§8.7 无关的白名单重提交也会重录同一个 token，把它们计进来会在第一次 quarantine
判定前就预充断路器、直接 fail-stop 掉本该重跑的那一轮。#1157 之前写的旧 journal
行没有这个字段，一律计 0（断路器保持断开）。**manifest 缺失的 terminal skip 先过
§8.7（#2555）**：None 车道上一条 `terminal_hydro_success` / `terminal_pipeline_success`
既缺 run manifest initial state、journal token 又是 stale lineage 时，先由 §8.7
判定——得到的是 `retry_journal_predecessor_identity_mismatch`（带戳、计入断路器）或
断路器已接管时的 blocked，而不是不带戳的 `retry_terminal_run_manifest_missing`；
只有 §8.7 不给判定（token 匹配、无记录 id、base key 不同）时才照旧发
`retry_terminal_run_manifest_missing`。两条路都照旧先查 per-model forcing witness。
lineage 匹配、manifest 却一直缺失的重跑仍没有自己的 retry budget（残余风险，未修）。
断路器随即接管（#1157）：

- 候选侧 decision 从 retry 降为
  `blocked_journal_predecessor_identity_quarantine`（进 `blocked_candidates[]`），
  evidence 带 `journal_predecessor_identity.{recorded_init_state_id,
  expected_init_state_id, occurrences}` 与
  `retry_policy.manual_retry_required=true`；
- discovery 侧该 cycle **不再占用** source 唯一的 oldest-first backfill 执行槽
  （pass evidence 里是一条 `selection_status=not_selected` +
  `selection_reason=journal_predecessor_identity_quarantine_breaker_engaged` 的
  source-cycle 条目，带两个 token）。

该 cycle 的完成度**仍然是 gap**，绝不会因断路器变成 complete；journal 不被写入
也不被删除。

### 两步核对

1. **确认是断路器而不是普通 quarantine**。候选侧读 `blocked_candidates[].reason`：
   是本 reason 才是断路器；仍是 `journal_predecessor_identity_mismatch`
   （decision `retry_journal_predecessor_identity_mismatch`）说明还在重跑收敛
   窗口内，**不要**人工干预，等下一个自然 pass。retry 只表示"还没数到任何一次
   带戳的失败收敛重跑"——它把"计数为 0"和"计数读不出来"（repository 无 accessor、
   行不可读，口径为 fail toward liveness）合在一起，阈值为 1 时两者对处置**没有
   区别**：都只能等重跑。retry evidence 里不带 `occurrences`（只有 blocked 那份
   带），所以别指望靠该字段区分这两种情形。
   该 cycle **整个不在** `blocked_candidates[]` 里（连 candidate 都没有）时**不是**
   "断路器没生效"，而是 discovery 侧已经在本 pass 释放了执行槽：去
   `predecessor_backfill` / source-cycle 选择证据里读那条
   `selection_status=not_selected` +
   `selection_reason=journal_predecessor_identity_quarantine_breaker_engaged` 的
   条目，两个 token 在那里。两个面**每个 pass 互斥**：cycle 拿到槽才会构造候选
   （于是出现在 `blocked_candidates[]`），槽被释放就不构造候选（于是只在
   not_selected 条目里可见）。
2. **核对两个 token 的差异面**。比 `recorded_init_state_id` 与
   `expected_init_state_id`：两者 base key（source / model / `valid_time=T`）必然
   相同，差的是 lineage 后缀（`_<predecessor_cycle_id>_f<lead>`）。后缀里
   predecessor cycle 与 lead 哪一项对不上，决定了下一步查的是 cadence 配置还是
   state index 的那一格。

### 处置

1. **看 state index 有没有期望那一格**。用 `expected_init_state_id` 的后缀去
   `NHMS_SCHEDULER_STATE_INDEX` 里找 `cycle_id` + `lead_hours` 相符、
   `usable_flag=true` 的条目。**有**：**先别急着断定是写侧**，还有第二种成因：
   该条目存在且 usable，却在下游被 `_validate_state_lineage`（registry 升级后的
   model package 版本 / checksum 漂移、超 max lead）或 QC 钩子拒绝——此时
   §8.7 的一次性偏好重置按设计回退到不带 lineage 的查找，于是**合法地**又记录了
   stale token；重跑晚于该条目发布（条目是重跑跑完之后才进 index 的）表现完全
   相同。这条路径**不留任何 operator 可见痕迹**：回退成功即 `init_state_rejection_code`
   为 `null`（钉在 `tests/test_warm_start_chaining.py::test_quarantine_rerun_resets_the_preference_when_the_preferred_entry_is_rejected`）。所以这一支要核的
   不只是"存在 + usable_flag"，还要核该条目与当代 generation 的**兼容性**
   （`model_package_checksum` / lineage 约束）以及它的发布时间是否晚于重跑；
   都对得上再回到写侧（run manifest / state 记录链路）排查。**没有**：这就是
   断路器存在的那一类——期望的 predecessor state 根本不存在，重跑只能反复选中
   同一个 wrong-lineage state。
2. **补齐期望的 predecessor state**：让 `expected_init_state_id` 后缀指向的那个
   predecessor cycle 真正跑一次并把 checkpoint 发布进 state snapshot index
   （与上一节第 4 步同法——正常调度整条 chain，不要手写 index 条目）。
3. **不要**把 `blocked_journal_predecessor_identity_quarantine` 加进两处
   forced-resubmit 白名单（`_FORCE_TERMINAL_RESUBMIT_DECISIONS` /
   `force_replacement_decisions`）来"放行"：那正是断路器要防的复活，会把
   fail-stop 变回无限重跑。
4. **补状态本身不会自己再入；用 `confirm-operator-reentry` 授权一次重跑**（#1555）。
   断路器是 fail-stop：journal 里那条 completed 行既不改写也不删除，所以即使第 2 步把
   期望的 predecessor state 补齐了，下一个 pass 读到的仍是同一个 stale token、同一个
   带戳计数。补齐之后，按 blocked evidence 的
   `retry_policy.operator_reentry_command` 记录一次钉住的确认物（先 dry run，再
   `--attest`）：

   ```bash
   /scratch/frd_muziyao/NWM/.venv/bin/python -m services.orchestrator.cli \
     confirm-operator-reentry \
     --journal-root "$NHMS_SCHEDULER_JOURNAL_ROOT" \
     --source-id <source_id> --cycle-time <cycle_time> --model-id <model_id> \
     --decision blocked_journal_predecessor_identity_quarantine \
     --pin <dry-run receipt 的 live.quarantine_rerun_count> \
     --recorded-init-state-id <journal_predecessor_identity.recorded_init_state_id> \
     --operator "<operator>" --reason "<why>"
   ```

   CLI 按 live 值核对：断路器必须已触发、token 必须等于 live 记录 token、`--pin` 必须
   等于该模型的 quarantine rerun 计数（provenance 命名该模型的 cohort master 数，不看终态、
   不分 token；**不是** `occurrences`），否则 exit 2 且不写。先不带 `--attest` 跑，
   从 receipt 的 `live.quarantine_rerun_count` 读 pin。确认物匹配（pin 严格相等，读侧不比
   token）时：
   discovery 侧该 cycle 不再释放执行槽，候选侧 decision 回到
   `retry_journal_predecessor_identity_mismatch`，`state_evidence` 带
   `operator_reentry_confirmation`，真实提交一次 quarantine 重跑（照常打 provenance
   戳）。**一次一授权**：重跑被接受提交时 rerun 计数即 +1（之后成功、失败、记录哪个 token 都
   不回退；Slurm 失败不会恢复确认物，需要时用新的 live 计数重新确认），pin 不再相等，下一
   pass 断路器重新接管；重跑在飞期间候选是 active，不会二次提交。只确认一个模型时，同
   cycle 其他断路器模型保持 blocked。确认物无撤销手段；已知限制（Slurm 失败的重跑、
   forcing 见证闸持续占槽、`hydro_run` 冻结 #2397）见 [`node22-control-plane-manual-recovery.md`](node22-control-plane-manual-recovery.md)。
   不需要、也不应该带外造一个新的 forecast 提交身份。
   **特别注意：给该行打 `manual_retry_marker` 是无效的**——
   `manual_retry_requested` 要到 `scheduler_state_decision.py:269` 才被评估，而
   terminal-success 系列 skip 在 `:220`（`terminal_hydro_success`）/
   `:235`（`terminal_completed_cycle`）/ `:257`（`terminal_pipeline_success`）
   就已返回，一条 completed 行永远走不到 manual retry 那一支；打了标记只会看到
   同一个 blocked reason 原样再来一遍。
5. **验证收敛**：确认放行的重跑完成后的下一个自然 pass，若 journal 记录了
   `expected_init_state_id`，§8.7 随即不再判定，cycle 转 complete，
   `blocked_candidates[]` 条目与 backfill `not_selected` 条目同时从 pass evidence
   中消失；否则断路器重新接管（rerun 计数已 +1）。候选仍显示 blocked ≠ 确认物未生效：先看
   dry-run receipt 的 live 计数是否已 +1（file journal 的 `hydro_run` 在同一 `run_id` 重跑时
   不更新，#2397，即使 rerun 拿到正确 lineage 也仍显示 breaker-blocked，§8.7 在 file journal
   上暂时无法由此收敛）；已 +1 就**不要重复确认**。

## `terminal_stage_forced_resubmit_veto`

### 含义

Issue #1199 引入的**有界 typed 收据**：当 terminal stage 的 forced-resubmit 判定是
**混合 cohort**（至少一个 basin 的 decision + canonical restart stage 满足
forced-resubmit 条件，且至少一个不满足）时，gate 照旧返回 `False`（合取判定
**逐字不变**，白名单 `_FORCE_TERMINAL_RESUBMIT_DECISIONS` / canonical stage
顺序规则都不动），并额外记录**第一个**不合资格 basin 的一张定形记录：

```json
{
  "schema": "nhms.chain.terminal_stage_forced_resubmit_veto.v1",
  "reason": "mixed_cohort_forced_resubmit_veto",
  "cycle_id": "gfs_2026062800",
  "pipeline_run_id": "cycle_gfs_2026062800",
  "terminal_job_id": "job_cycle_gfs_2026062800_forecast",
  "canonical_job_stage": "forecast",
  "cohort_size": 2,
  "qualifying_request_count": 1,
  "first_veto_candidate_id": "gfs:2026-06-28T00:00:00Z:model_b:forecast_gfs_deterministic",
  "first_veto_model_id": "model_b",
  "first_veto_basin_id": "basin_model_b",
  "veto_decision": "skip_terminal",
  "canonical_restart_stage": "forecast",
  "veto_cause": "decision_not_in_whitelist"
}
```

字段全为**有界标量**：schema/reason 两个稳定 token、cycle/pipeline run/terminal
job/canonical stage 身份、cohort 规模与合资格请求数、首个 veto 的
candidate/model/basin 身份、veto decision、canonical restart stage（可空）、
稳定 cause。`canonical_restart_stage` 按与判定相同的来源优先级
（`restart_stage` → `restart_from_stage` → context 兜底）解析，**即使**该 basin
卡在 decision 白名单一关也照常带出（上面的例子就是非白名单 `skip_terminal`
但 restart stage 仍是 `forecast`）；只有完全解析不出来才为 `null`。每个文本
字段都受单一名义上限 `FORCED_RESUBMIT_VETO_TEXT_FIELD_MAX`（256）约束——正常
生产 ID/token 逐字不变，超限值截断并以稳定后缀标记。**没有** basin 列表、原始
`state_evidence`、路径、URI、secret 或 journal 内容。一次 orchestration
invocation 至多一张：后面的 stage 检查或更多 veto basin 都不覆盖第一张。

记录只挂在 veto basin 自己的返回 `candidate_outcome` 上，并在 scheduler 执行
证据里以同名**顶层字段**投影到该候选行（bounded 摘要也会原样保留它）；兄弟候选
行不带副本。判定为 `True`（全员合资格）或零个合资格（`False`）时**不产生**
记录——后者不是"混合 incident"，不要当 veto 处置。

`veto_cause` 的稳定取值与含义：

| cause | 含义 |
|---|---|
| `state_evidence_missing` | 该 basin 的 `state_evidence` 缺失或不是 mapping |
| `decision_not_in_whitelist` | `state_evidence.decision` 不在两处 forced-resubmit 白名单里 |
| `restart_stage_unavailable` | decision 在白名单，但 canonical restart stage 解析不出来（`None`） |
| `stage_before_restart_stage` | 白名单内且 restart stage 存在，但 terminal job stage 早于 restart stage（`_STAGE_ORDER` 顺序规则） |

### 处置

1. **先分清是"混合 veto"还是"零请求"**。读到这张记录说明 gate 返回了 `False`
   且 cohort 里至少有一个 basin 原本合格——它的 replacement 被另一个 basin
   挡住。**没有**记录而 gate 是 `False`（例如 `blocked_candidates[]` 里全员非
   白名单 decision）是零请求 cohort，不是被否决，处置按对应 typed reason，不
   是本节。
2. **看 `first_veto_*` 与 `veto_cause` 定位是哪个 basin、卡在哪一关**：
   `decision_not_in_whitelist` → 查该 basin 的 decision 为什么没进白名单（正常
   是 `blocked_*` 或 `skip_*` 系，属正确 fail-closed，不要为了放行去改白名单）；
   `restart_stage_unavailable` → 该 basin 缺可续跑 restart 点（处置同 failed-basin
   retry 手册的 restart 口径）；`stage_before_restart_stage` → restart 点在 terminal
   stage 之后，等 restart 点到站或按链推进。**不要**把 `blocked_journal_*
   identity_quarantine` 一类 blocked decision 加进两处白名单来"放行"——那正是
   断路器要防的复活。
3. **零提交的核对**。收到这张记录的那一轮 pass，对应 terminal stage 没有提交
   replacement——这是**正确**行为（合取判定没变）。要确认本轮真的零提交，读
   `counts.submitted_count` 与 `model_run_evidence[].submitted`，不要只靠这条
   记录本身。
4. **验证**：把 `veto_cause` 指出的那一关修好后，下一个自然 pass 该 basin 转合格，
   cohort 全合格时 gate 回 `True` 且**记录消失**——记录只在混合 cohort 出现。

## `canonical_identity_mismatch`

### 含义

`evaluate_canonical_readiness`（`workers/canonical_converter/converter.py`）的
canonical readiness reason，挂在候选的 `state_evidence.canonical_readiness.reason`
上。它只表示：**该 cycle 已有 canonical 行**，但这些行 lineage 上的 policy identity
或 source-object identity 与本 cycle 期望的 identity 对不上（换过 policy、换过源
对象、部分行缺 identity）。行上完全缺 lineage 的旧行报的是
`canonical_lineage_missing`，不是本 reason。

零行新鲜周期（还没 ingest 任何 canonical 行）**不是**本 reason：自 #2042 起它报
`missing_canonical_variables`（有 required 变量时）。此前零行周期因"没有任何
identity 可匹配"被误报为 `canonical_identity_mismatch`。

### 现场区分

看同一份 `canonical_readiness` evidence：

| 字段 | 有行 identity 冲突 | 零行新鲜周期 |
|---|---|---|
| `candidate_row_count` | `> 0` | `0` |
| `identity_rejected_row_count` | 通常 `> 0` | `0` |
| `policy_identity_matched` / `source_object_identity_matched` | 至少一个 `false` | 期望 identity 非空时为 `false`（没有行可匹配，不是冲突） |
| `reason` | `canonical_identity_mismatch` | `missing_canonical_variables` |

`*_identity_matched=false` 单独不能判定冲突，必须结合 `candidate_row_count`。

### 处置

1. **有行 mismatch**（`candidate_row_count > 0`）：scheduler 硬 block，候选进
   `blocked_candidates[]`。按 lineage 修复处理——查清旧 canonical 行来自哪个
   policy / 源对象，重转或清理后再让下一个自然 pass 重新判定。不要为了放行去改
   期望 identity。
2. **零行新鲜周期**（`candidate_row_count == 0`）：正常新鲜 ingest，scheduler 的
   fresh-zero-row 判定照常送 convert / forecast，无需处置。**例外：候选带
   `operator_reentry_confirmation` 块时**，这条 convert 改写会被 sink 拒绝
   （见下面的 `blocked_operator_reentry_restart_stage_refused`）——那不是零行判定
   出错，是一次性授权只覆盖 `forecast`。
3. **旧冻结 index**：#2042 之前写入的 forecast_index（如 2026-09-14 记录时 node-22 上
   `gfs_2026090312` 的 `forecast_index_*.json`）里零行候选仍带旧的假
   `canonical_identity_mismatch`；这些文件不回写，按上表用
   `candidate_row_count == 0` 识别为零行即可。

## `blocked_operator_reentry_restart_stage_refused`

### 含义

reason `operator_reentry_restart_stage_not_forecast`。#1555 round-4 的 **sink 拒绝**：
候选带 `operator_reentry_confirmation` 块（断路器或 strict 预算的一次性签字），但它
**实际会重启的阶段不是 `forecast`**。重入 provenance 只在 forecast cohort 的
reservation 处写，所以从别的阶段重启就意味着"计数是否 +1"取决于 operator 没有授权的那个
阶段是否跑成功——成功才顺带戳到，失败就是「真提交了、计数没动、确认物还在」。这类事件被
整体拒绝：**不提交、不消费、确认物保持待用**。

判定在**候选清单构建完成之后**统一做一次（`_build_candidates` 的返回点，晚于 §8.6
predecessor 的头插），读的是候选自己的 `state_evidence`，与它继承自哪个 decision 无关；
比较是**正向**的 `== "forecast"`：阶段缺失 / `null` / 空串和任何具名的更早或更晚阶段
一样被拒。`fresh_ingestion.mode == "full_chain"` 会让 run manifest 的**顶层**
`restart_stage` 被抹掉，因此即便 evidence 写着 `forecast`，守卫算出的也是"无阶段"而被拒。

这里的"无阶段"指的是**守卫算出来的**阶段，不是 chain 的起跑点——顶层键空着**不等于**
chain 会从第一个阶段跑起（回退机制见下面「处置」第 2 条的 `null` / 缺失 那一档）。守卫的
阶段与 chain 会解析出的阶段**并不总相等，契约也不是相等**：顶层键为真时两者读同一个值、
一致；为假或被 full_chain 抹掉时守卫算 `None`、正向比较直接拒，**无论** chain 会从内嵌
`state_evidence` 或 `restart_from_stage` 解析出什么。也就是说，带确认物的候选可能因为一个
chain 其实不会起跑的阶段被拒，但绝不会因为一个 chain 会起跑的阶段被放行。

### 证据形状

```
state_evidence.decision = "blocked_operator_reentry_restart_stage_refused"
state_evidence.reason   = "operator_reentry_restart_stage_not_forecast"
state_evidence.operator_reentry_sink_refusal = {
  refused_restart_stage,        # 被拒的那个阶段，原样保留（不改写回 forecast）
  refused_restart_from_stage,
  effective_restart_stage,      # run manifest 真正会带的那个（full_chain 时为 null）
  fresh_full_chain,             # true 表示 manifest 会被剥掉 restart_stage
  confirmation: {decision, request_id}
}
state_evidence.retry_policy = {automatic_retry_allowed: false, manual_retry_required: true,
                               operator_reentry_command: "confirm-operator-reentry",
                               recovery_runbook: "node22-control-plane-manual-recovery"}
```

`operator_reentry_confirmation` 块原样保留在**未摘要**的 evidence 上。有界摘要从
`state_evidence` 里只拉 10 个字段（`_BOUNDED_CANDIDATE_STATE_EVIDENCE_KEYS`，
`services/orchestrator/scheduler_evidence_payload.py:33-58`）：`decision` /
`missing_forcing_repair_status` / `quarantined_skip_reason` / `operator_action_required` /
`predecessor_emission_blocked` / `retry_attempt` / `retry_limit` / `retry_occurrences` /
`manual_retry_required` / `refused_restart_stage`（最后一个是 #1555 为本 decision 新加的）；
行级字段（`candidate_id` / `model_id` / `status` / `reason` 等，`:10-32`）另行原样保留。
其余一律消失，**包括 `operator_reentry_confirmation` 整块**和
`operator_reentry_sink_refusal` 里除 `refused_restart_stage` 以外的**所有**字段。
保留条件是逐字段的 `value is not None`，**产出方没写的字段保持缺失、不会被补成 null**——
所以 `refused_restart_stage` 本身为 `null` / 缺失的那类拒绝，摘要里连这个键都不出现，
只能靠 `decision` 辨识。要读全字段必须回到未摘要的整份 pass evidence。

### 处置

1. 该 decision **不在**两处 forced-resubmit 白名单里
   （`_FORCE_TERMINAL_RESUBMIT_DECISIONS` / `force_replacement_decisions`，两者都是
   `retry_*` 的封闭集合），不要为了放行去加。
2. 看 `operator_reentry_sink_refusal.refused_restart_stage` 判断改写源头：
   - `convert` + `restart_reason = raw_manifest_ready_without_canonical`：canonical
     readiness 不 ready 而 NFS raw manifest 就绪，触发了"复用 raw 再 convert"改写。
     **带外修好 forecast 之前的那份输入**——补齐该 cycle 的 canonical 行（或修好
     canonical readiness index 的身份），不要试图让它从 convert 跑。
   - `forcing`：见 `--repair-missing-forcing` 与确认物互斥那条（见下面的相关文档）。
   - `null` / 缺失 / `fresh_full_chain: true`：sink 比较的是 run manifest **顶层**
     `restart_stage` 会携带的值（`services/orchestrator/scheduler_candidates.py::_candidate_effective_restart_stage`），
     这几种情形下它是 `None`。chain 原先在顶层缺失时回退读 basin 内嵌的
     `state_evidence.restart_stage` / `restart_from_stage`，这条回退已由 #2416 退役：
     `services/orchestrator/chain_runtime_utils.py::_restart_stage_from_basins` 现在只读顶层键。
     manifest 对 fresh full-chain 候选不写该键，其余情形可能写入一个下游阶段的
     `restart_from_stage` 回退值（`services/orchestrator/scheduler_candidate_manifest.py::_manifest_restart_stage`），
     chain 会从那里起跑。sink 的比较是正向的（`== "forecast"`），`None` 一律拒掉——
     只会多拒、不会误放。处置不变：同样带外先修输入。
   - 更晚的阶段（`state_save_qc` / `parse` 等）：来自失败态重导出，同样不是本次授权覆盖的范围。
     `state_save_qc` 失败而 forecast 已成功的候选，人工出口是 manual-retry marker 打在 **cohort master id** 上
     （不是 hydro run id，也不是 `confirm-operator-reentry`）；自有 forecast 产出可证明时只从 `state_save_qc`
     重启，否则整 cohort 从 convert 重跑（#2600），步骤见
     [`node22-control-plane-manual-recovery.md`](node22-control-plane-manual-recovery.md) 的
     「forecast 已成功、`state_save_qc` 失败」小节。

   **先确认这条拒绝是不是"确认物本身坏了"**：`operator_reentry_sink_refusal.malformed_confirmation`
   为 `true` 时，说明 `operator_reentry_confirmation` 这个键存在但不是对象（具体类型见同块的
   `confirmation_type`），sink 与阶段无关地直接拒——这时上面按 `refused_restart_stage` 找改写源头
   是白找。**这个判别字段不进有界摘要**（只有 `refused_restart_stage` 被拉），所以在摘要过的 pass 里
   这类拒绝与普通的阶段不符拒绝**长得一模一样**；要分辨必须回到未摘要的整份 pass evidence。
3. 输入修好后的**下一趟自然 pass**：确认物仍然待用、pin 仍然相等，候选从 `forecast`
   重启、在 reservation 处被戳、计数 +1，**恰好消费一次**；再之后的 pass 回到原来的
   fail-stop blocked，旧 pin 返回 `pin_mismatch`。不需要、也不应该重新签一次。
4. 修不好输入时不要绕：没有把这类候选放行的合法通道。

## 错误码 `STATE_SAVE_SUBMIT_AMBIGUOUS`（#2584）

不是 blocked reason，是 `state_save_qc` 行的 `error_code`。含义：该阶段的提交已进入 Slurm Gateway 调用边界，
失败又不是"已证明的拒绝"（gateway 502、响应不可解析、超时等），Slurm 可能已经接收了作业。原始 gateway 错误码
保留在该行 `submission` 事件 details 的 `origin_error_code`（例如 `SLURM_PARSE_ERROR`），`error_message` 保持原文。

- 它是 transient 码（`transient_slurm_runtime`），走阶段内自动重试（有退避，受 `retry_limit` 约束），第一次失败**不会**
  直接落成 `permanently_failed`。只要重试还没用完，值守不用动手；这**不等于**永远不需要人工处理，见下一条。
- 重试与仍在跑的原作业并发是安全的：checkpoint 对象原子写、同 checksum 幂等，index 写入有锁与 preimage CAS，
  copyback 以 run 为权威；最坏情况是重试失败、落回 `permanently_failed`（即 #2584 之前的状态）。
- **重试耗尽**：阶段内最后一次重试仍失败时，retry service 当趟就把该行标成 `permanently_failed`，`error_code` 仍是
  `STATE_SAVE_SUBMIT_AMBIGUOUS`。调度器随后判 `decision: permanent_failure`、blocked reason
  **`permanent_failure_guard`**（行状态为 `permanently_failed` 时优先于其他 reason），`failure.reason_code` 为
  `STATE_SAVE_SUBMIT_AMBIGUOUS`、`failure.limit_exhausted: true`。只有该行仍停在 `failed` / `submission_failed`
  （例如那一趟在打永久标记之前就中断了）时，reason 才会是 `retry_limit_exhausted`。
- 被证明拒绝（`submit_disposition = rejected`）或未进入 gateway 边界的失败保留原始错误码，按该码照旧分类（非 transient
  码当趟就被标成 `permanently_failed`，判 `permanent_failure_guard`）。重试耗尽和这类失败都需要人工处理：把 manual-retry marker 打在
  **cohort master id** 上，见 [`node22-control-plane-manual-recovery.md`](node22-control-plane-manual-recovery.md)
  「forecast 已成功、`state_save_qc` 失败」小节。

## 多成员 cohort 的失败归属与 `cohort_membership_unprovable`（#2603）

多成员 execution cohort（run id `cycle_<src>_<stamp>_<stage>_cohort_<12hex>`）的下游 master 行不带 `model_id`。file
journal 读候选状态时，先按**每条行自己**记录的 `cohort_members` 给这种行打一个 `cohort_membership` 标注，再做压缩；
不借用同 run 其他行的列表或并集。标注出现在候选状态 `pipeline_jobs[]` 上，下游判定只读标注、不重算：

| `cohort_membership` | 判据 | 对该候选的效果 |
|---|---|---|
| `member` | 行自己的 `cohort_members`（forcing / forecast 行，及 #2603 起的 parse / state_save_qc / publish 行）含本模型 | forcing / parse / state_save_qc / publish 行当作候选自己的行：失败、permanence、`retry_count`、attempt floor 与成功都算数。forecast master 只打标注、不归属——它的逐成员真相在按模型投影的 task 行上（#2559），再归属一次会改变单模型判定 |
| `non_member` | 行自己的完整成员记录不含本模型（兄弟 cohort，#2543；partial forcing 后收窄的下游行） | 行和它的事件一起从候选状态里去掉，成功与失败都不影响 |
| `incomplete` | 行自己的成员记录被截断、长度不符、到上限或有空 `model_id` | 该行 `permanently_failed` 时判 blocked `cohort_membership_unprovable` |
| `unwitnessed` | 行自己没记成员（历史行、裸 `cycle_<src>_<stamp>`、#2603 之前写下的下游行——即使同 run 的 forcing / forecast 行记了成员） | 语义与 #2603 之前完全一致（成功照旧计入，失败照旧不归属） |

**部分失败的 `member` array 行**（`partially_failed`，或由它标成的 `permanently_failed`）只把失败记给**自己那个 task**
failed / cancelled / unverified（聚合事件里缺席）的成员。逐 task 结果取自该行聚合 `status_change` 事件（`status_to=partially_failed`）的
`details.task_results[].model_id/status`，在事件压缩前读取；结果写在同一行的 `cohort_task_outcome`：

| `cohort_task_outcome` | 对该候选的效果 |
|---|---|
| `failed` | 行原样（失败侧照常归属） |
| `succeeded` | 该候选看到的行 `status=succeeded`、`error_code=null`，行的真实状态在 `cohort_row_status`；成功记给它，下一趟不重投 |
| `unknown` | 聚合事件缺失或 task 列表缺 / 重复 `model_id`、或含该行成员以外的模型：该行不归属给任何成员（等同 `unwitnessed`） |

- **多成员 cohort 的 state_save_qc 重试耗尽**：cohort 行 `permanently_failed` 后，每个成员候选判
  `decision: permanent_failure`、blocked **`permanent_failure_guard`**，`failure.stage=state_save_qc`、
  `retry_policy.automatic_retry_allowed=false`、`attempt` 等于 cohort 行的 `retry_count`——与单模型 cohort 同一口径。只重跑
  部分成员的 `…_state_save_qc_cohort_<d'>` restart cohort 由它自己记录的成员归属，成功只记给这些成员。部分失败行
  （例如 3 个 task 中 2 成 1 败）只阻塞 task 失败的成员，task 成功的成员记为成功（见上方 `cohort_task_outcome` 表）。
- **`cohort_membership_unprovable`**（blocked，`decision: blocked_cohort_membership_unprovable`，在 `list-operator-actions` 的待办集合里）：可见的 `permanently_failed` cohort 行成员记录不完整，无法证明它属于谁，按
  fail-closed 阻塞，不自动重试。候选自己在该阶段或之后已有终态成功（带本模型 / 本 run 的行，或 `member` 行）时不受它
  影响。出口同 `permanent_failure_guard`：把 manual-retry marker 打在该 cohort 的 run id 上
  （`FileJournalRetryService.record_manual_repair`，见 manual-recovery runbook），下一趟即解除。

## `missing_forecast_output_recompute_exhausted`（#3478）

### 含义

输出缺失重算（`decision: retry_missing_forecast_output`）是这样一条通道：下游 `parse` / `state_save_qc` / `publish` /
`copyback` 失败，而 journal 里没有可用的 forecast 输出（hydro run 不是成功态，也没有“`output_uri` + forecast 成功行”）时，
从 `forecast` 重跑。它不读普通 retry 预算（#1161），所以 #3478 之前没有上限。现在它有自己的上限：**每个候选每个
cycle 2 次**。调度器第 3 次得出同样的决定时，候选判 blocked，`decision: blocked_missing_forecast_output_recompute_exhausted`，
不再提交 forecast。

- **计数口径**：该 cycle 的 forecast cohort **master** 行里，`missing_output_recompute_model_ids`（提交预留时按 basin
  decision 落下的戳）含本模型的条数。不看行的状态：预留后被释放、被 Slurm 拒绝、或作业失败的都算。同一次链调用里的
  inline 重试和 partial-array 嵌套重试不再落戳，所以一次调度决定计 1。reconcile 复制到 per-model terminal 行的那份不计；
  只带 §8.7 quarantine 戳或预算重入戳的 master 不计；#3478 之前写的行没有这个字段，计 0。
- **不清零**：上限是常量 2，没有 env key；计数只增不减。所以提交侧出问题（forecast 提交被 Slurm 拒绝、预留由 reconcile 释放）
  连续两趟时，处于这个形态的候选也会到上限，之后同样要靠 marker。
- **读不出计数就不设限**：journal 读失败时重算照旧（fail toward liveness，与 §8.7 断路器同向）。
- **先于它的判定照旧**：记录的 forcing 包缺失仍是 `missing_forcing_package_uri`；状态顶层 `permanent: true` 仍是
  `permanent_failure_guard`（`copyback` 是 `missing_copyback_source`）。这两种情况不会显示成本 reason。
- **冻结面**：该 cycle 的完成判定读作 `gap`，继续占着本 source 的 backfill 名额，与 `permanent_failure_guard` 的 cycle
  相同；没有断路器那样的释放。

### 上限不覆盖的两种情形（#3493）

Owner 2026-11-30 裁定：接受现状，不改代码。排查时知道它们存在即可。

1. **同步后留着旧的重算证据**。候选首次判定为重算，随后的 Slurm 状态同步让重新判定返回空；候选身上仍留着
   `decision: retry_missing_forecast_output`，而上限读的是重新判定的结果，会放行。表现是计数已到 2 的候选又提交了一次
   forecast：该 cycle 带本模型戳的 forecast master 行多出第 3 条，之后被拦下时 `occurrences` 读到 3。只在打桩的同步后状态下
   复现过，没有找到能产生这个序列的真实 journal。
2. **混合 cohort 里不落戳**。同一 cycle 里重启点都在 `forecast` 的候选归成一个 cohort。cohort 里另一个成员的决定不在
   forced-resubmit 白名单、而这个 cohort 的 run id 已有成功的 forecast 记录时，链沿用那条终态 forecast（#1199），
   不预留、不落戳，重算成员的计数不增，上限不触发。表现是 `retry_missing_forecast_output` 连续多趟出现，forecast
   master 行数却不增加。这种情形下没有 forecast 被重跑。按 #3493 的分析，它持续到
   另一个成员离开 cohort 为止（例如它的普通 retry 预算用尽）；此后重算成员单独成 cohort，重新预留并落戳，再从 forecast
   重跑至多 2 次后被拦下。这条收敛路径是读代码得出的，没有测试钉住。

两种情形的出口与下面“处置”相同：先找输出为什么不被记为可用，再用 manual-retry marker。

### 证据形状

blocked 行的 `state_evidence`：

| 字段 | 值 |
|---|---|
| `decision` / `reason` | `blocked_missing_forecast_output_recompute_exhausted` / `missing_forecast_output_recompute_exhausted` |
| `restart_stage` / `restart_from_stage` | `forecast`（被拦下的那次重算本来要从哪里重启） |
| `native_shud_resubmitted` / `replacement_submitted` / `force_native_shud_rerun` | 都是 `false` |
| `retry_policy.automatic_retry_allowed` / `manual_retry_required` | `false` / `true` |
| `retry_policy.occurrences` / `occurrence_threshold` | 计数 / `2` |
| `retry_policy.recovery_runbook` | `failed-basin-retry` |
| `retry_policy.attempt` / `retry_limit` / `override_reason` | 被拦下的那次重算留下的读数：普通预算的 attempt 与上限，`missing_forecast_output_recompute`。不代表还会自动重试 |
| `failure.stage` / `failure.reason_code` | 失败的下游阶段和它的错误码 |

`list-operator-actions` 把它列为待办，`occurrences` 即计数，`attempt` / `retry_limit` 是上表那两个读数。bounded 摘要档的
pass 证据不保留 `occurrence_threshold` 与 `recovery_runbook`，listing 不读这两个字段，列出的内容与完整档相同。

### 处置

1. **先找原因**：两次从 forecast 重算之后输出仍不被记为可用。看 `failure.stage` / `failure.reason_code`，该 cycle 的
   forecast master 与 task 行是否成功，run 目录下的输出是否还在。原因不修，下一步只是再失败一次。
2. **出口是 manual-retry marker**（`scripts/node22_manual_retry_failed_runs.py`，先预览再 `--execute`；命令与纪律见
   [`node22-control-plane-manual-recovery.md`](node22-control-plane-manual-recovery.md)）。marker 的车道在本通道之前，
   不受上限约束，它提交的 forecast master 不落戳、不动计数。cohort 的无 `model_id` `state_save_qc` 行失败时，marker 打在
   **cohort master id** 上，会重跑全部成员。`confirm-operator-reentry` 不接受这个 decision。
3. **marker 从哪里重启按 #2600，不按本通道的口径**：journal 记录了该候选自己的 forecast 成功（hydro run 成功态，或有点名
   本模型 / 本 run 的 forecast 成功行）时，从失败的那个下游阶段重启，**不重跑 forecast**；否则重跑全链。
   无论从哪里重启，已是 `succeeded` 的 forecast master 都被沿用、不会重提：链只重提失败态的行
   （`_terminal_stage_needs_manual_retry`），marker 的 decision 不在强制重提名单里（#3492 实测）。
4. **手工重跑之后同样的形态再出现**，候选在下一趟立刻再次 blocked（计数不清零），需要再处理一次。
5. **已知限制（#3506）**：journal 记着 forecast 成功、而输出实际已经不在时，marker 只重跑下游，目前没有让它从 forecast
   重跑的操作员命令；自动重算通道在 hydro run 为成功态时也不触发（两条路都只读 journal，不看磁盘）。先把产物恢复到
   原路径再标 marker；无法恢复时带着 blocked 行证据升级给 scheduler owner，不要手改 journal。
   #3492 查过本通道与 marker 两个“输出是否可用”判定的差异：只在“forecast 成功行在、`output_uri` 不在、hydro run
   非成功态”时不同，而 `output_uri` 在 hydro run 建行时就写入，生产 journal 上基本不可达，所以两个判定没有合并。

## 错误码 `SLURM_STATUS_QUERY_UNAVAILABLE` / `STAGE_RUNTIME_STATUS_PERSIST_FAILED`（#2570 A）

两者都是 stage 结果 `reconcile_unverified` 的 `error_code`，unit 的成员记为 reconciling（不是 `submission_failed` /
`PRODUCTION_ORCHESTRATION_FAILED`），**不会重投**：该行保留已绑定的 Slurm id 与失败前的运行态，下一趟 pass 开头的
restart reconcile（`reconcile_inflight_jobs`，只读 sacct、从不提交）把它推到真实终态，链随后从下游继续。

- `SLURM_STATUS_QUERY_UNAVAILABLE`：轮询里 gateway 状态查询失败会原地重试到作业 deadline；deadline 到时若至少失败过一次，
  以此码结束，**不写**任何终态（不走 `SLURM_JOB_TIMEOUT`，那是 transient 码，会重投一个只是状态未知的作业）。失败次数与最后的
  异常类型在 stage 结果 `accounting.poll_isolation`。deadline 到时从未查询失败的，仍走原来的 timeout 路径。
- `STAGE_RUNTIME_STATUS_PERSIST_FAILED`：轮询中运行态写入（`update_pipeline_job_status` / 运行态 CAS）抛出非冲突异常。之后
  该阶段不再做任何仓库写或 gateway 调用（聚合、status override、accounting 事件、日志发布、`_after_cycle_stage_terminal`）。
  `ACCEPTED_SUBMIT_RUNTIME_TRANSITION_CONFLICT` / `…_UNAVAILABLE` 仍按原样抛出，不归入此码。
- `status_change` 事件写失败只计数（`accounting.poll_isolation.pipeline_event_write_failures`）并告警，链照常继续。
- 连续出现时先查 journal 所在卷（`df -h /scratch`）与 gateway 隧道，不要手工改行状态。

## `active_duplicate_pipeline` + reserved-held forecast master + `ambiguous_fallback_match`（#2655）

不是 blocked reason，是 skip reason（`decision: skip_active`；自 #2666 起 `active_status: reserved` 并带
`held_reservations`，见下一节。此前 `active_status` 通常是成员 hydro_run 的 `created`：master 停在 `reserved`、从未走到终态，
成员就一直被判在飞）。它不在 `blocked_candidates` 里；自 #2668 起 `list-operator-actions` 从
`restart_reconcile.reserved_unbound.outcomes[]` 把它列成 `held_reservation_unresolved`（见下一节），此前只能从症状反查：

- 同一 source/cycle 的整批成员每趟都 `skip_active` / `active_duplicate_pipeline`，后一 cycle
  `backfill_deferred_waiting_for_prior_cycle`，常见为 gfs 与 IFS 同时冻结；
- 该 cycle 的 forecast master（`job_cycle_<source>_<cycle>_..._forecast`）在 journal 中是 `status=reserved`、
  `slurm_job_id=null`、`reconciliation_reason_class=comment_accounting_unproven`；
- 每趟 `restart_reconcile.reserved_unbound.outcomes[]` 对它给出 `action=ambiguous_fallback_match`、`match_count=2`、
  `durable_write_count=0`。

成因：计算角色的 Slurm 集群明确不存 comment（`AccountingStoreFlags=(null)`；`w3` 上 2026-11-27 复核，见
[receipt](receipts/2026-11-27-w3-pgrep-and-slurm-accounting-flags.md)），不明确的 forecast 提交只能靠 #1565
名字窗口兜底绑定；同一趟里 gfs 与 IFS 相隔几秒提交，两个 array 落进彼此的窗口，只数个数就永远是"歧义"。自 #2655
起兜底额外读 `sacct SubmitLine`，按其中 `--comment=nhms_idem:<idempotency_key>` 精确排除别家的 array，
pass evidence 的 `fallback_match_basis` 标出是按 `submitline_exact` 还是退回 `name_window_count` 判的；forecast
不明确提交的原因（网关错误码）记在 `submission_ambiguous` 事件 details 的 `origin_error_code` /
`origin_error_message`，master 行本身**不**记 `error_code`（被 identity-blocked 释放的行会拷贝该行，带上瞬时码就会被
自动重试、重复提交）。

绑定后的收敛与异常 outcome：

- 一趟大约只绑一行：querier 共享的整次查询时间预算被第一行绑定的 journal 扫描用完，同趟其余 held 行报瞬时
  `query_unavailable` / `process_unavailable`，后续 pass 逐行绑定；**不要**因此 demote。
- `journal_quarantined` + `file_journal_reconcile_inventory_migration_invalid`（field `pipeline_jobs`）：
  `pipeline-jobs/` 下有非 `.json` 残留。运维规则：scheduler journal 根下不放任何备份/残留文件（先例 #1925），
  移出 journal 根并保留备份；**不要** demote。
- 窗口里全是别家 key 的 master：`fallback_no_match`（不被 stall probe 压制，会告警），按 failed-basin-retry.md
  Disposition 第 3 条做确认已死核对。
- `SubmitLine` 让兜底查询字节数约翻倍，长期 held 的宽窗口会更早碰到 2 MiB 预算并 fail-closed 为 `query_unavailable`。

处置入口：[`failed-basin-retry.md`](failed-basin-retry.md)「Automatic unique fallback on an explicitly comment-less
cluster」与 Disposition 第 2 条（completed but unbound）；自动兜底永远判不出来的行（`ambiguous_fallback_match`、
窗口饱和的 `query_unavailable`）走 `bind-reserved-job`（#2668），见 failed-basin-retry.md「Disposition — completed or
running but unbound: the guarded operator bind」；计算控制主机上的操作顺序见
[`node22-control-plane-manual-recovery.md`](node22-control-plane-manual-recovery.md)「`active_duplicate_pipeline` +
reserved-held forecast master」。作业已完成或仍在跑时**不要** `demote-reserved-job`（会重投整批 cohort），也不要
打 manual-retry marker。

## `active_duplicate_pipeline` + `active_status: reserved`：held accepted-submit reservation（#2666）

候选状态里只要有一行 `status=reserved` 且没有真实 Slurm 绑定（`slurm_job_id` 为空或 `local`、无 `array_task_id`），
候选就判 skip `active_duplicate_pipeline`，evidence 为 `decision: skip_active`、`active_status: reserved`、
`held_reservations[]`（按 `_job_state_evidence` 投影，最多 `candidate_state_job_limit` 行）、`replacement_submitted: false`。
含义：这次提交结果不明确（网关超时，或 pass 在 reserve 之后、bind 之前死掉），Slurm 可能已经接收并在跑；再提交就会让同一批
run 在同一 run 目录里跑两遍（#2666：IFS 0925 12Z 的 57553 / 57637，basin 18 被撞成 `OUTPUT_ROW_COUNT_MISMATCH`）。

- 在所有 resume / retry / terminal / failure / manual-retry 分支之前判定：forcing 已成功、hydro 是 `created`、cycle 里有或没有
  失败行、`terminal_hydro_success` 形态都一样；不看 held 行的 stage（forecast / state_save_qc / parse …），也不看它的
  `cohort_membership`（`member` / `unwitnessed` / `incomplete` 都挡；`non_member` 兄弟 cohort 行已被 journal 去掉，不挡），
  更不看 reconcile 给它的 reason class（瞬时 `query_unavailable`、`comment_accounting_unproven`、`ambiguous_fallback_match`
  一样挡）。
- 冻结面：该 cycle 的完成判定读作 `gap`，后一 cycle / backfill 等它；retention frontier 把它当在飞。held 期间本应
  `permanent_failure_guard` / `missing_upstream_artifact` / `cohort_membership_unprovable` 的候选也读作 skip，
  不会以这些 decision 出现在 `list-operator-actions` 里。
- **可见面（#2668）**：restart reconcile 解不开的 held 行由 `list-operator-actions` 列成 decision
  `held_reservation_unresolved`（按 `job_id` 去重，`reason` 是 reconcile action，带 `operator_command`、
  `submission_attempt_started_at`、`recovery_runbook`）：`ambiguous_fallback_match` 每趟都列（`bind-reserved-job`）；
  `legacy_unversioned_read_only` / `multiple_matches_blocked` 每趟都列（`escalate`）；`query_unavailable` /
  `fallback_no_match` / `absence_unconfirmed`（`triage`）与 `identity_mismatch_blocked` / `stale_attempt_blocked` /
  `journal_quarantined`（`escalate`）在 attempt anchor 距 pass 开始 ≥ 6h（或未知）后才列；forcing master（job id 以
  forcing stage 结尾，#2675）按同样的列出规则，但 `multiple_matches_blocked` / `query_unavailable` 给 `bind-reserved-job`、
  其余一律 `escalate`，且不带 `follow_up_issue`；其他非 forecast 行一律 `escalate`；只有 legacy 未版本化 master 带 `"#2674"`。
  下一趟跑过 reconcile 的 pass 不再报该行时条目消失。restart reconcile 被跳过或 `reserved_unbound_error` 的 pass
  记在 `restart_reconcile_unscanned_passes`，不改退出码（exit 0 不为只在这些 pass 里出现的 held 行背书）。
- **出口**：restart reconcile 的自动绑定（`matched_bound`，之后按 inflight 投影照常续跑，例如 forecast 已成功就从
  `state_save_qc` 续）；`bind-reserved-job`（#2668，运维用 `sacct` 核实本行 master 后绑定，写的是与自动兜底绑定完全
  相同的持久元组外加一条 `operator_verified_bind` 审计事件，见 [`failed-basin-retry.md`](failed-basin-retry.md)
  「Disposition — completed or running but unbound: the guarded operator bind」）；`demote-reserved-job`（仅在按
  Disposition 确认作业已死之后）；或 identity-blocked 释放（`reservation_lost` / `identity_mismatch_released`）。
  forcing 车道的 held master 也走 `bind-reserved-job`（#2675）：`SubmitLine` 须带本 attempt 的 comment 与
  `--array=0-<n-1>[%k]`，加 `--slurm-user` / `--slurm-account`，写与自动 forcing 绑定完全相同的元组外加一条
  `operator_verified_bind`（`lane=forcing`），见 [`failed-basin-retry.md`](failed-basin-retry.md)「Disposition — held
  forcing master: the forcing bind」；`sacct`/`squeue` 里没有任何 master 带本 attempt 的 comment 时走 `demote-reserved-job`（#2682，写与自动 absence permit 相同的行外加一条 `operator_verified_absence` 事件），见 [`held-forcing-absence-exit.md`](held-forcing-absence-exit.md)。legacy 未版本化 master（`legacy_unversioned_read_only`，形态
  (c)）自 #2674 起当前 writer 不再产生：每个 journal writer 都以 `file_journal_legacy_unversioned_reserved_forecast_master`
  拒写（零字节），历史导入在建 journal root 之前预扫并整体拒绝；列出来的只能是 #2674 之前写下的行，一律升级给
  scheduler owner，绝不手改 journal（2026-09-28 node-22 生产 journal 中此类行为 0）。
  **manual-retry marker 不是出口**：marker 不会越过 held 行，打了也只是等 reconcile。一趟大约只绑一行（见上一节），
  多行 held 时逐趟解冻，属预期。

## `scheduler_non_db_free_arm_reached`（`SchedulerModeInvariantError`，#3255）

### 含义

R2b 之后 scheduler 只有 DB-free 一种模式：`ProductionSchedulerConfig` 把
`scheduler_db_free_required` 固定为 `true`，`NHMS_SCHEDULER_DB_FREE_REQUIRED`
不再选模式（`unset` / `false` / `true` 结果相同），构造参数
`scheduler_db_free_required=False` 照收但被忽略。#3256（R2c-1）已删除 SQL
factory 分支和 `scheduler_core.py` / `scheduler_runtime.py` 里其余的非 DB-free
模式分支，#3257（R2c-2）已删除 SQL reconcile store，#3258（R2c-3）已删除
PostgreSQL scheduler lease（scheduler pass 只拿 file lease）；还会抛
`SchedulerModeInvariantError`（直接继承 `Exception`，不是
`ValueError` / `RuntimeError` / `OSError`）的只剩下表一处，带两个字段：

- `code`：固定 `scheduler_non_db_free_arm_reached`；
- `site`：`<module>:<function>`，见下表。

| `site` | 触发条件 | 何时抛 | 删除归属 |
|---|---|---|---|
| `scheduler_core:_default_orchestrator_for` | scheduler 没有 journal repository（`active_repository is None`） | 候选执行时，此时 pass 已持锁 | 不是模式分支，group 4 不删 |

它不是 evidence 里的 blocker，而是异常，直接抛到调用方（`nhms-pipeline`
CLI 以 traceback 退出），不写最终 pass evidence。`scheduler_core:_default_orchestrator_for`
在候选执行时抛：异常经 `scheduler_execution` 的并发结果原样重抛，`run_once`
的 `finally` 停心跳并释放锁。

它也**不会**由运维 env 触发——env 设成 `false` 照样跑 DB-free。能触发它的只有代码缺陷：
一个 scheduler 在没有 journal repository 时去建 orchestrator
（`scheduler_core:_default_orchestrator_for`；以前这里会回落到
SQL orchestrator repository 工厂（已随 R3 #3260 删除），现在 fail closed）。拿锁不再有
typed refusal：`_build_scheduler_lease` 无条件返回 file lease，`NHMS_SCHEDULER_LOCK_BACKEND`
设成 `postgres` 时由 selector preflight 在拿锁之前以 `db_free_selector_db_backed` 挡下。

### 与 selector / DATABASE_URL blocker 的区别

backend selector 与 `DATABASE_URL` 的 fail-closed 不变，仍是 pass evidence
里 `db_free_runtime.blockers[]` 的 typed blocker，在拿锁之前以
`preflight_blocked` / `execution_boundary=db_free_runtime_preflight_blocked`
结束 pass：

| 现场 | blocker `code` |
|---|---|
| selector 未设置 | `db_free_selector_missing` |
| selector 为空串 | `db_free_selector_blank` |
| selector 为 `postgres` / `psycopg` 等 DB 值 | `db_free_selector_db_backed` |
| selector 为其他非 `file` 值 | `db_free_selector_non_file` |
| scheduler env 仍含 `DATABASE_URL` | `database_url_forbidden` |

没有任何 selector 默认值被改成 `file`：缺哪个就按上表挡哪个。

### 处置

1. 不要去改 `NHMS_SCHEDULER_DB_FREE_REQUIRED`——它已不影响 scheduler 模式
   （它仍是 manifest 与 Slurm 作业 env 的契约字段，模板里保留）。
2. 记下 `site` 与触发它的命令 / 调用方，按代码缺陷立 issue 给 scheduler
   owner；`scheduler_core:_default_orchestrator_for` 额外核对该 pass 是否本该
   因 preflight 被挡（blocked pass 不建 journal repository）。
3. 不要手改 journal 或回退到 DB 路径绕过；SQL 编排路径已退役（#3227）。

## 相关文档

- [`current-production-ops.md`](current-production-ops.md) — 当前生产值守手册。
- [`failed-basin-retry.md`](failed-basin-retry.md) — 候选级 retry 预算与
  `blocked_strict_warm_start_init_state_mismatch` 的人工再入口径。
- [`node22-control-plane-manual-recovery.md`](node22-control-plane-manual-recovery.md) —
  `confirm-operator-reentry` 的用法、拒绝原因与已知限制。
