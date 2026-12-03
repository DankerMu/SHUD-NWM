## MODIFIED Requirements

### Requirement: IFS 结果解析入库

系统 SHALL 满足「IFS 结果解析入库」要求。

IFS 预报运行的 SHUD 输出解析后写入 river_timeseries。

#### Scenario: 正常解析入库

WHEN IFS hydro_run status = `"succeeded"`
THEN output_parser 读取 SHUD 输出文件
AND 写入 `hydro.river_timeseries`，关联 IFS 的 run_id
AND hydro_run status 更新为 `"parsed"`

#### Scenario: 06/18 周期 end_time 动态设置

WHEN 编排器为 IFS 06/18 周期的 basin 组装 forecast runtime manifest（调度器的 source horizon 元数据给出该周期 `max_lead_hours` = 144）
THEN hydro_run.end_time = cycle_time + 144h（而非固定 168h）
AND runtime manifest 中 forecast_horizon_hours = 144

#### Scenario: 06/18 周期结果时间范围

WHEN 解析 IFS 06/18 周期的预报结果
THEN river_timeseries 时间范围为 start_time 到 start_time + 144h（共 49 个时间步）
AND 不包含 144h-168h 的数据点
