## MODIFIED Requirements

### Requirement: 点击代站弹出当前 station-series forcing 曲线

点击代站点要素 SHALL 打开 M11 代站曲线窗（桌面形态为可拖拽窗，移动形态为 `mobile-curve-sheet` 定义的抽屉），按 `station_id` 经 `loadHydroMetStationSeries` + `validateHydroMetStationSeriesIdentity` 拉取并校验，渲染当前 station-series route 可返回的 echarts 曲线（PRCP/TEMP/RH/wind/Rn）。
`Press` 不得被当作当前 route 的可用曲线；若 UI 暴露该变量，MUST 显示 unavailable/omitted 状态。身份不符时 MUST 显示空态而非伪造曲线。
当前 disk-backed route 的阻断身份字段为 `station_id`、`model_id`、`source_id` 和 `cycle_time`；`forcing_version_id` 是 deprecated/non-blocking provenance，不得单独作为 popup 身份 mismatch gate。
该代站曲线容器 MUST use the same curve-window contract as other M11 curve windows — draggable in desktop form, a non-draggable sheet in mobile form — rather than a MapLibre geographic `Popup` container; "popup" below names that curve window.

#### Scenario: 代站当前变量曲线渲染
- **WHEN** 点击代站点且其 station-series 通过身份校验
- **THEN** popup 渲染 `PRCP`、`TEMP`、`RH`、`wind`、`Rn` 的 echarts 曲线
- **AND** popup 不为 `Press` 绘制可用曲线，除非未来 route 明确重新提供该变量
- **AND** in desktop form the window is draggable by its header or drag handle

#### Scenario: 代站曲线的质量标记如实显示
- **WHEN** 某变量某来源的 station-series 带有非 ok 的质量标记、被截断，或上报点数超过显示上限 `HYDRO_MET_STATION_SERIES_DISPLAY_LIMIT`
- **THEN** popup 在该变量上为该来源显示 `<源> QC <标记>`、`<源> truncated` 或 `<源> capped <渲染点数>/<上报点数>` 徽标
- **AND** 没有这些情况的来源不显示徽标

#### Scenario: 代站身份不符空态
- **WHEN** station-series 的 station_id/model_id/source_id/cycle_time 与选中产品身份不一致
- **THEN** popup 显示身份不符空态，不绘制曲线
