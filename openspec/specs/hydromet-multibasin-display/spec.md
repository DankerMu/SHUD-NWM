# hydromet-multibasin-display Specification

## Purpose
Define how the single-map display at `/` serves many basins: every basin the basin discovery endpoint returns is part
of the national overview, with no basin selector and no hard-coded list, river segments and stations discovered through
map layers and popups instead of list modules, and every data request derived from the latest-product identity of the basin the feature belongs to.

## Requirements

### Requirement: 河段发现迁移到地图 popup

Pre-M26 `/hydro-met` legacy redirect-era segment list/search/pagination evidence SHALL be treated as historical only. Current `/` single-map display SHALL discover river segments through map layers and feature popups, and MUST NOT reintroduce the retired full-list/search/pagination/filter module. Historical `stream_order` filter evidence also remains retired context unless a later change explicitly designs a map-layer filter.

#### Scenario: 地图点选定位河段
- **WHEN** 用户从当前 `/` 单图展示入口点选河段要素
- **THEN** popup 加载该河段的 q_down 曲线，并且不依赖 retired list search

#### Scenario: 历史列表证据不恢复为当前契约
- **WHEN** pre-M26 historical evidence mentions segment list pagination
- **THEN** current `/` display treats that evidence as superseded by map-layer
  discovery and does not restore the retired list module

#### Scenario: stream-order 过滤保持 retired context
- **WHEN** pre-M26 historical evidence mentions stream-order filtering
- **THEN** current `/` display does not require a `stream_order` list filter
  unless a later change explicitly designs a map-layer filter

#### Scenario: 河段曲线窗没有拿到流域
- **WHEN** 河段曲线窗打开时没有流域（点选的河段要素不带流域，也无法由其流域版本反查）
- **THEN** 曲线窗如实说明未能确定该河段所属流域、暂无预报数据，不发起 latest-product 与 forecast-series 请求
- **AND** MUST NOT 提示用户“选择流域”：页面没有流域选择器

### Requirement: 站点发现迁移到地图 popup

Pre-M26 `/hydro-met` legacy redirect-era station list/search/variable-filter evidence SHALL be treated as historical only. Current `/` single-map display SHALL discover stations through the meteorology-station map layer and popups, while station series data remains honest: PRCP/TEMP/RH/wind/Rn may render when available, and `Press` is unavailable/omitted unless the current station-series route supports it.

#### Scenario: 地图点选定位站点
- **WHEN** 用户从当前 `/` 单图展示入口点选站点 marker
- **THEN** popup 加载该站点可用 forcing 曲线或明确 unavailable，不依赖 retired list search

#### Scenario: 历史变量筛选不恢复为当前契约
- **WHEN** pre-M26 historical evidence mentions filtering stations by variable
  coverage
- **THEN** current `/` display treats it as superseded by map-layer discovery
  unless a later change explicitly designs a map-layer filter

#### Scenario: QC 筛选保持 retired context
- **WHEN** pre-M26 historical evidence mentions QC list filtering
- **THEN** current `/` display does not require a QC list filter, while any shown
  station series quality flags remain truthful

#### Scenario: 变量缺失明确标注
- **WHEN** 某站点缺少某 forcing 变量
- **THEN** 该变量曲线显示明确 unavailable，不绘制假曲线

#### Scenario: 代站曲线窗没有拿到流域
- **WHEN** 代站曲线窗打开时没有流域
- **THEN** 曲线窗如实说明未能确定该站点所属流域、暂无数据，不发起 latest-product 与 station-series 请求
- **AND** MUST NOT 提示用户“选择流域”：页面没有流域选择器

### Requirement: strict identity 贯穿多流域（前端一致性）

当前 `/` 单图展示入口（兼容 `/hydro-met` legacy redirect alias）的所有数据请求 MUST 与选中产品身份一致：latest-product 携带每个流域各自的 `basin_id` 与 strict identity（`source`/`cycle_time`/`run_id`/`model_id`）；河段/站点/forecast-series 复用现有路由参数（如 `basin_version_id`/`segment_id`/`issue_time`，由同一 latest-product 产品身份派生）。前端 MUST NOT 手工输入 identity 或绘制假曲线。本要求 SHALL 以前端一致性校验实现，不要求为 forecast-series/station-series 新增后端 identity 参数。

#### Scenario: 请求参数派生自同一产品身份
- **WHEN** 用户点选某个流域的河段查看 q_down
- **THEN** forecast-series 请求的 `basin_version_id` 等参数与该 latest-product 产品身份一致，不手输、不串用其他产品身份

### Requirement: 全国总览流域清单数据驱动

当前 `/` 单图展示入口（兼容 `/hydro-met` legacy redirect alias）SHALL 从流域发现接口（`GET /api/v1/basins?has_display_product=true`）加载流域清单，并把返回的每个流域都纳入全国总览。清单 MUST 翻页取全：按固定页长带 `limit` / `offset` 逐页请求，直到某一页返回的条数少于页长（该接口的响应不带总数，页长不足是唯一的末页信号）。任一页请求失败或形状不符时，整个清单加载失败，MUST NOT 使用已取到的页。页数达到上限（代码常量 `BASIN_LIST_MAX_PAGES`）而末页仍是满页时，清单加载同样以失败结束（归类为暂不可用，不是数据形状异常），MUST NOT 把截断的清单当作完整清单使用。两页之间清单发生变动时，同一次加载内按 `basin_id` 去重、保留首次出现。清单加载失败时全国总览不含任何流域，并沿用流域清单加载失败的既有错误提示；页面不提供流域选择器，MUST NOT 要求用户先选定流域才展示数据。前端 MUST NOT 维护硬编码的流域白名单。

#### Scenario: 新流域自动纳入全国总览
- **WHEN** 后端发现接口返回新增流域，用户打开当前 `/` 单图展示入口或通过 `/hydro-met` legacy redirect alias 进入
- **THEN** 该流域与其余流域一同纳入全国总览：气象代站图层的取数范围包含它；前端代码无需修改

#### Scenario: 流域数超过一页时取全
- **WHEN** 发现接口第一页返回的条数等于页长
- **THEN** 前端继续请求下一页（`offset` 递增一个页长），直到某页条数少于页长，并把各页流域按返回顺序合并后纳入全国总览
- **AND** 第一页条数少于页长时只发一次请求

#### Scenario: 页数触顶时显式报错
- **WHEN** 已请求 `BASIN_LIST_MAX_PAGES` 页且每页都是满页
- **THEN** 流域清单加载以失败结束，不再请求下一页；地图 bootstrap 与 enrichment 两个阶段共用这一次取数，都得到流域清单（`basins`）归类为暂不可用的错误（`basins: 暂不可用`），全国总览不含任何流域
- **AND** 未开启气象代站叠加层时，页面的总览空态提示显示该错误

#### Scenario: 中途某页失败不留半份清单
- **WHEN** 第一页是满页，而后续某一页请求失败或形状不符
- **THEN** 整个清单加载失败（请求失败归类为暂不可用，形状不符归类为数据异常），已取到的页不进入全国总览

#### Scenario: 跨页重复的流域只算一次
- **WHEN** 两页之间清单变动，使同一个 `basin_id` 出现在相邻两页
- **THEN** 合并结果中该流域只保留首次出现的那一条
