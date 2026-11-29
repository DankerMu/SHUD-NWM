# ops-display-downgrade Specification

## Purpose
Define how operations entry points degrade in `display_readonly` mode: `/ops` and `/monitoring` leave the main
navigation while their routes and read-only semantics stay, `/ops` remains a read-only diagnostic page that a viewer
may open only when runtime config reports the read-only role, entry visibility follows runtime config rather than
build-time constants, and the backend's deny-control boundary is unchanged.

## Requirements

### Requirement: display_readonly 下运维入口降级

在 `display_readonly` 运行模式下，主导航 MUST NOT 显示 `/ops` 与 `/monitoring` 入口；在 `compute_control`/`dev_monolith` 模式下 SHALL 保持现有导航不变。

#### Scenario: 只读节点隐藏运维入口
- **WHEN** 前端运行于 `display_readonly`（由 runtime config 报告）
- **THEN** 主导航不出现 `/ops` 与 `/monitoring` 入口

#### Scenario: 计算/开发模式保持导航
- **WHEN** 前端运行于 `compute_control` 或 `dev_monolith`
- **THEN** `/ops` 与 `/monitoring` 导航行为与本变更前一致

### Requirement: /monitoring 降级保持路由与语义

在 `display_readonly` 下 `/monitoring` 同 `/ops` 一并从主导航降级；其路由 MUST 保留、诊断/只读语义 MUST 保持现状，MUST NOT 因隐藏导航而删除路由或改变既有访问行为。

#### Scenario: /monitoring 隐藏导航但路由保留
- **WHEN** 前端运行于 `display_readonly`
- **THEN** 主导航不出现 `/monitoring` 入口，但 `/monitoring` 路由仍可直接访问且只读语义不变

### Requirement: /meteorology 合同门控保持不变

本变更 MUST NOT 改变 `/meteorology` 的现有合同门控行为（`hasMinimumMeteorologyContracts()`）：合同未就绪时不作为生产化入口，就绪时保持现有行为。改动 `NavBar`/`App` 时 MUST NOT 误删或绕过该门控。

#### Scenario: 合同未就绪时仍不展示
- **WHEN** minimum meteorology contracts 未满足
- **THEN** `/meteorology` 不出现在主导航、不作为生产化入口，与本变更前一致

#### Scenario: 合同就绪时行为不变
- **WHEN** minimum meteorology contracts 满足
- **THEN** `/meteorology` 的现有展示/导航行为保持不变

### Requirement: 运维路由与只读边界保留

`/ops` 路由 MUST 保留并可经 role-gated 方式内部访问；当 runtime config 同时明确报告 `service_role=display_readonly` 与 `display_readonly=true` 时，`/ops` 作为只读诊断面 SHALL 允许 viewer 直达，不得使用角色伪装。该例外 MUST NOT 扩展到 `/monitoring` 或 `/system/model-assets`，也不得放宽任何控制行为。display_readonly 的后端边界防护（retry 返回 `409 CONTROL_PLANE_MANUAL_ACTION_REQUIRED`、cancel 路径在任何角色下都不是路由（#3394）、queue-depth `503`、无 Slurm 控制请求）及其测试 MUST 保持不变。

#### Scenario: 内部诊断仍可访问
- **WHEN** 具备 operator/model_admin/sys_admin 角色的用户直接访问 `/ops`
- **THEN** 页面以“内部诊断”形态可访问，不再以“运维工作台”作为业务化主交付

#### Scenario: 只读展示 viewer 可访问诊断页
- **WHEN** runtime config 同时报告 `service_role=display_readonly` 与 `display_readonly=true` 且 viewer 直接访问 `/ops`
- **THEN** 页面渲染只读诊断面
- **AND** `/monitoring` 与 `/system/model-assets` 的既有 RBAC 门保持不变
- **AND** 不显示 role selector、retry 或 cancel 控件

#### Scenario: runtime 缺失或冲突
- **WHEN** viewer 访问 `/ops` 但 config 缺失、加载超过 10 秒或双字段不一致
- **THEN** 按既有 RBAC 拒绝；加载等待有界，晚到的有效 readonly config 可恢复只读访问

#### Scenario: 只读边界不被削弱
- **WHEN** display_readonly 下触发 retry
- **THEN** 仍返回 `409 CONTROL_PLANE_MANUAL_ACTION_REQUIRED`，不发 Slurm 控制请求，不写终态

### Requirement: 前端角色来源使用 runtime config

前端判定运维入口显隐 MUST 使用后端 `GET /api/v1/runtime/config` 的 `service_role`/`display_readonly`，MUST NOT 依赖编译期硬编码角色假设。

#### Scenario: 角色由 runtime config 驱动
- **WHEN** runtime config 报告 `service_role=display_readonly`
- **THEN** 前端据此隐藏运维入口，不依赖 build-time 角色常量
