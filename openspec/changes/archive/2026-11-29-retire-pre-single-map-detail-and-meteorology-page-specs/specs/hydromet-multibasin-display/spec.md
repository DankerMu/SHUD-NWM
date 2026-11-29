# hydromet-multibasin-display

## REMOVED Requirements

### Requirement: 流域选择器数据驱动

**Reason**: 页面没有流域选择器：全国总览从流域发现接口取回清单后把每个流域都纳入展示（`apps/frontend/src/stores/overviewDataStore.ts` 的 `fetchBasins`，`apps/frontend/src/pages/OverviewPage.tsx`），不存在 "切换流域" 这一操作。

**Migration**: 由下面的 "全国总览流域清单数据驱动" 取代。场景 "切换流域刷新展示" 不保留：页面没有切换操作，各流域以自己的 `basin_id` 取 latest-product 由 "strict identity 贯穿多流域（前端一致性）" 陈述。

## ADDED Requirements

### Requirement: 全国总览流域清单数据驱动

当前 `/` 单图展示入口（兼容 `/hydro-met` legacy redirect alias）SHALL 从流域发现接口（`GET /api/v1/basins?has_display_product=true`）加载流域清单，并把返回的每个流域都纳入全国总览；页面不提供流域选择器，MUST NOT 要求用户先选定流域才展示数据。前端 MUST NOT 维护硬编码的流域白名单。

#### Scenario: 新流域自动纳入全国总览
- **WHEN** 后端发现接口返回新增流域，用户打开当前 `/` 单图展示入口或通过 `/hydro-met` legacy redirect alias 进入
- **THEN** 该流域与其余流域一同纳入全国总览：气象代站图层的取数范围和点击流域边界定位的范围都包含它；前端代码无需修改

## MODIFIED Requirements

### Requirement: strict identity 贯穿多流域（前端一致性）

当前 `/` 单图展示入口（兼容 `/hydro-met` legacy redirect alias）的所有数据请求 MUST 与选中产品身份一致：latest-product 携带每个流域各自的 `basin_id` 与 strict identity（`source`/`cycle_time`/`run_id`/`model_id`）；河段/站点/forecast-series 复用现有路由参数（如 `basin_version_id`/`segment_id`/`issue_time`，由同一 latest-product 产品身份派生）。前端 MUST NOT 手工输入 identity 或绘制假曲线。本要求 SHALL 以前端一致性校验实现，不要求为 forecast-series/station-series 新增后端 identity 参数。

#### Scenario: 请求参数派生自同一产品身份
- **WHEN** 用户点选某个流域的河段查看 q_down
- **THEN** forecast-series 请求的 `basin_version_id` 等参数与该 latest-product 产品身份一致，不手输、不串用其他产品身份
