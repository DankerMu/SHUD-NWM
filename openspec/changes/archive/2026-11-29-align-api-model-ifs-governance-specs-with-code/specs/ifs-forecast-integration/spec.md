## MODIFIED Requirements

### Requirement: IFS Forcing 生产

系统 SHALL 满足「IFS Forcing 生产」要求。

IFS canonical 数据可通过现有 forcing 生产流程转换为 SHUD 模型驱动数据。

#### Scenario: 正常 forcing 生产

WHEN IFS forecast_cycle status = `"canonical_ready"`
AND 调用 forcing 生产流程，source_id = `"IFS"`
THEN 对每个 model_instance 的每个 met_station 执行空间插值
AND 生成 forcing_version 记录，`source_id` = `"IFS"`
AND forcing_version_id 格式 = `"forc_ifs_{compact_cycle}_{model_id}"`
AND forecast_cycle status 更新为 `"forcing_ready"`

#### Scenario: IFS RH 使用计算值

WHEN forcing 生产读取 canonical `relative_humidity_2m`
THEN 使用 IFS canonical 转换阶段已计算好的 RH 值（来自 Magnus 公式）
AND 不再二次计算

#### Scenario: 06/18 周期 forcing 时间范围

WHEN 源为 IFS 06/18 周期（max_lead_hours = 144）
THEN forcing 时间范围覆盖 0h-144h（非 0h-168h）
AND forcing_version.lineage_json 记录 `"max_lead_hours": 144`

#### Scenario: IFS net_radiation 直接使用

WHEN source_id=IFS 且 canonical 产品包含 `net_radiation` 但不包含 `shortwave_down`
THEN forcing producer 直接使用 `net_radiation` 作为 SHUD Rn 输入
AND 不因缺少 `shortwave_down` 报错
AND forcing_version_component 关联 Rn 到 net_radiation canonical 产品

#### Scenario: IFS 降水 mm/step 转 mm/day

WHEN forcing producer 读取 IFS canonical 降水（`prcp_rate_or_amount`，单位 `mm/day`）
THEN 原值写入 SHUD `PRCP`（mm/day），换算系数为 1.0
AND canonical 降水单位不是 `mm/day` 时 forcing 生产报错，不做隐式换算
AND 步长累积量到 mm/day 的换算（× 24 / step_hours）只在 canonical 转换阶段执行一次

---

### Requirement: Slurm 模板多源支持

系统 SHALL 满足「Slurm 模板多源支持」要求。

Slurm sbatch 模板支持 IFS 数据源。

#### Scenario: sbatch 模板路由

WHEN 编排器为 IFS 周期提交预报链的 convert 和 forcing 阶段
THEN `convert_canonical.sbatch` 调用 `nhms-canonical convert`，`--source-id` 取环境变量 `NHMS_SOURCE_ID`，`--cycle-time` 取环境变量 `NHMS_CYCLE_TIME`
AND `produce_forcing_array.sbatch` 以 `--manifest-index` 和 `--task-id` 调用 forcing producer 的 `produce` 命令，source_id、cycle_time、model_id 取自 manifest index 中该 array task 的条目

#### Scenario: sbatch 模板向后兼容

WHEN `NHMS_SOURCE_ID` 未设置或为空
THEN `convert_canonical.sbatch` 以 `GFS` 作为 `--source-id`

#### Scenario: IFS 下载不经 Slurm 模板

WHEN IFS 周期需要下载原始 GRIB2
THEN 下载由 node-27 上的 `scripts/node27_download_cycles.py` 调用 `nhms-ifs download --cycle-time <cycle_time>` 完成（GFS 为 `nhms-gfs download`）
AND `infra/sbatch/` 下没有模板调用 `nhms-ifs` 或 `nhms-gfs`，预报链的第一个 Slurm 阶段是 convert
