# single-map-shell-routing Specification

## Purpose
Define the routing shell of the display frontend: the root route renders one full-screen map with no top navigation,
the older display routes redirect to it with history replacement while preserving the original query and mapping their
meaning onto query parameters, and the operations routes stay reachable, are never redirected, and keep their role
gating.

## Requirements

### Requirement: 展示端为单一全屏地图入口，无顶部导航

展示端 SHALL 以根路由 `/` 渲染单一全屏地图页（`DisplayMapPage`），且 `AppShell` MUST NOT 再渲染顶部 `NavBar`（全国总览/水文气象/气象数据/水文预报/洪水预警/产品监控 等导航链接）。地图区域 SHALL 占满视口高度（去除 `--m11-nav-height` 预留）。

#### Scenario: 根路由渲染全屏单页地图
- **WHEN** 用户访问 `/`
- **THEN** 渲染单页地图（`M11Layout`/`m11-shell` 在场），页面 MUST NOT 含顶部 `NavBar` 导航链接

#### Scenario: 去导航后地图全屏
- **WHEN** 单页地图渲染
- **THEN** 布局高度 MUST 基于全视口（`--m11-nav-height` 归 0），不因移除导航而留白或塌陷

### Requirement: 旧展示路由收敛/重定向到单页

`/overview`、`/hydro-met`、`/meteorology`、`/forecast`、`/basins/:basinId`、`/segments/:segmentId` SHALL 重定向到单页 `/`。重定向 MUST 用 `replace`（不污染历史回退栈），且 MUST 保留原始 search query（深链状态不丢），同时附加语义映射参数：`/meteorology`→附加 `metStations=1`。`/basins/:basinId` 与 `/segments/:segmentId` MUST NOT 把路径参数带进 query：流域详情模式已退役（#2109 裁决 B），河段深链从不打开河段曲线窗、`segmentId` 查询键已删除（#3495 A1）。两个路径参数都被丢弃，原始 search 里的 `basinId`、`segmentId` 键由单页 query 规范化剥离。同名键冲突时 MUST 以原始 search 的值为准（保留用户既有状态）。

#### Scenario: 旧展示路由重定向
- **WHEN** 用户访问 `/overview`、`/hydro-met`、`/forecast` 任一
- **THEN** 浏览器 URL 以 `replace` 落到 `/`，渲染单页地图

#### Scenario: 带语义的重定向保留 query
- **WHEN** 用户访问 `/meteorology`
- **THEN** 落到 `/?metStations=1`

#### Scenario: 旧 basins 路由丢弃路径参数
- **WHEN** 用户访问 `/basins/basins_qhh?source=ifs`
- **THEN** query 规范化之前的重定向目标为 `/?source=ifs`
- **AND** 最终 URL 路径为 `/`、保留 `source=ifs`、不含 `basinId` 键，渲染全国总览

#### Scenario: 深链原始 search 不丢失
- **WHEN** 用户访问带状态的深链（如 `/meteorology?source=IFS&time=2026-06-05T18:00:00Z`）
- **THEN** 重定向落点保留原始 `source`/`time` 等参数并附加 `metStations=1`；若语义映射键与原始 search 同名，取原始 search 的值
- **AND** 重定向落点 MUST NOT 附加已退役的主图层状态 `layer=met-stations`

#### Scenario: 旧 segments 路由丢弃路径参数
- **WHEN** 用户访问 `/segments/seg_001?source=ifs`
- **THEN** query 规范化之前的重定向目标为 `/?source=ifs`，单页渲染全国总览，不打开河段曲线窗，MUST NOT 伪造选中河段或乱指流域
- **AND** 最终 URL 路径为 `/`、保留 `source=ifs`、不含 `segmentId` 键

### Requirement: 运维路由保留且 RBAC 不变

`/ops`、`/monitoring`、`/system/model-assets` SHALL 保持可达，且这些路由 MUST NOT 被重定向到单页。`/monitoring` 与 `/system/model-assets` 的 `RBACGate` 角色门控（operator/model_admin/sys_admin 等）MUST 与本变更前一致；`/ops` 仅在 runtime config 同时明确报告 `service_role=display_readonly` 与 `display_readonly=true` 时允许 viewer 渲染只读诊断面，其他运行模式仍保持原角色门控。

#### Scenario: 运维路由仍受 RBAC 门控
- **WHEN** 具备 operator 角色的用户访问 `/ops`
- **THEN** 渲染运维页（非重定向到 `/`），RBAC 行为与变更前一致

#### Scenario: 无权限用户被 RBAC 拒绝
- **WHEN** 无运维角色的用户访问 `/monitoring`
- **THEN** 仍按既有 `RBACGate` 行为拒绝，不因去导航而放宽

#### Scenario: display_readonly viewer 访问只读 ops
- **WHEN** viewer 在 runtime config 同时报告 `service_role=display_readonly` 与 `display_readonly=true` 时访问 `/ops`
- **THEN** 渲染只读诊断面而不重定向到 `/`
- **AND** runtime config 缺失、冲突或不是 display_readonly 时仍按既有 RBACGate 拒绝
