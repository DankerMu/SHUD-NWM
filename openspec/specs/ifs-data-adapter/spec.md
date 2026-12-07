# ifs-data-adapter Specification

## Purpose
Define the IFS source adapter: data-source registration, discovery of published cycles, download-manifest
construction, GRIB2 download with mirror fallback, classification of upstream errors by HTTP status, retries and
rate-limit handling without an in-command wait, file verification, a per-cycle record of which mirror delivered
each file, and conversion to canonical meteorological
variables with recorded lineage. Forecast-cycle status tracks each stage, and
the `nhms-ifs` and `nhms-canonical` commands run them.

## Requirements

### Requirement: IFS 数据源注册

系统 SHALL 满足「IFS 数据源注册」要求。

系统启动时自动在 `met.data_source` 表中注册 IFS 数据源。

#### Scenario: IFS 数据源初始化

WHEN IFS adapter 首次初始化
THEN `met.data_source` 表中存在记录：
  - `source_id` = `"IFS"`
  - `source_name` = `"IFS Open Data"`
  - `source_type` = `"forecast"`
  - `status` = `"enabled"`
  - `native_format` = `"GRIB2"`
  - `adapter_name` = `"ifs_adapter"`
  - `config_json` 包含 `cycle_hours_utc`, `lead_time_policy`, `variables`, `preferred_source`, `fallback_sources`

#### Scenario: 重复初始化幂等

WHEN IFS adapter 再次初始化且 `met.data_source` 已有 IFS 记录
THEN 更新 `config_json` 但不报错

---

### Requirement: IFS 周期发现

系统 SHALL 满足「IFS 周期发现」要求。

适配器能自动发现指定日期的可用 IFS 预报周期。

#### Scenario: 发现单日全部 4 个周期

WHEN 调用 `discover_cycles(cycle_date="2026-05-01")`
THEN 返回最多 4 个 `CycleDiscovery`，cycle_hour 分别为 0, 6, 12, 18
AND 每个 CycleDiscovery 包含 `available: bool` 标记
AND 可用周期在 `met.forecast_cycle` 中 upsert 记录，status = `"discovered"`

#### Scenario: 发现日期范围内的周期

WHEN 调用 `discover_cycles(cycle_date="2026-05-01", end_date="2026-05-03")`
THEN 返回 3 天 × 4 周期 = 最多 12 个 CycleDiscovery

#### Scenario: 数据尚未发布

WHEN 目标周期的 IFS 数据尚未在 ECMWF Open Data 上发布
THEN 对应 CycleDiscovery 的 `available` = `false`
AND 不在 `met.forecast_cycle` 中创建记录

---

### Requirement: IFS 下载清单构建

系统 SHALL 满足「IFS 下载清单构建」要求。

为已发现的周期构建 GRIB2 文件下载清单。

`build_manifest` SHALL 把清单持久化到 `raw/IFS/{compact_cycle}/manifest.json`，但有一种情形例外：周期在 `met.forecast_cycle` 里的状态正是 `raw_complete`、该行记录的 `manifest_uri` 就是这份清单的 URI、且该对象存在时，`build_manifest` SHALL NOT 覆盖已存的清单——它记录着周期完成时每个 raw 文件的校验和，是「幂等下载」判断文件是否可信的依据。此时 `build_manifest` 仍返回按当前配置构建的清单，并照常登记周期行。

#### Scenario: 00/12 周期清单（168h）

WHEN 调用 `build_manifest(cycle_time="2026-05-01T00:00:00Z")`
THEN 清单包含 forecast_hour 0, 3, 6, ..., 168（共 57 个时间步）
AND 每个时间步包含 8 个变量：`2t`, `2d`, `10u`, `10v`, `tp`, `sp`, `ssr`, `str`
AND `manifest.source_id` = `"IFS"`
AND manifest JSON 持久化到 `raw/IFS/{compact_cycle}/manifest.json`

#### Scenario: 06/18 周期清单（144h）

WHEN 调用 `build_manifest(cycle_time="2026-05-01T06:00:00Z")`
THEN 清单包含 forecast_hour 0, 3, 6, ..., 144（共 49 个时间步）
AND manifest metadata 包含 `"max_lead_hours": 144`

#### Scenario: 自定义 forecast_hours

WHEN 调用 `build_manifest(cycle_time=..., forecast_hours=[0, 3, 6])`
THEN 清单仅包含指定的 3 个时间步

#### Scenario: 已完成周期的清单不被覆盖

WHEN 对一个状态为 `raw_complete`、清单已存在的周期调用 `build_manifest`
THEN 已存的 `manifest.json` 不被替换
AND 返回的清单按当前配置构建

#### Scenario: 未完成周期的清单照常持久化

WHEN 对一个新周期，或状态不是 `raw_complete` 的周期调用 `build_manifest`
THEN 清单写入 `raw/IFS/{compact_cycle}/manifest.json`，已存在时被替换

### Requirement: IFS GRIB2 下载

系统 SHALL 满足「IFS GRIB2 下载」要求。

从 ECMWF Open Data 下载 GRIB2 文件到本地对象存储。一个文件在一次命令内对每个镜像源只尝试一轮，命令内不轮询等待；所有镜像源都没能给出该文件时，本次下载立即失败，由下一次定时运行重试。

#### Scenario: 正常下载全部文件

WHEN 调用 `download_plan(manifest)` 且所有文件可用
THEN 所有 GRIB2 文件写入 `raw/IFS/{compact_cycle}/` 目录
AND 每个文件计算 SHA256 校验和
AND `met.forecast_cycle` status 更新为 `"raw_complete"`

#### Scenario: 镜像源切换

WHEN 排在前面的镜像源以 404、403、429 / 503 或网络错误没能给出文件
THEN 切换到尝试顺序里的下一个镜像源；尝试顺序是配置顺序（默认 aws → azure → google → ecmwf；直连的 ecmwf 只要配置了就固定在配置顺序末位），本次命令内已因网络错误排到最后的镜像源按「网络重试耗尽的镜像源 SHALL 在本次命令的后续文件中排到最后」后移，直连的 ecmwf 始终最后
AND 由网络错误、403 或 429 / 503 响应引起的切换记录到日志

#### Scenario: 文件在所有镜像源上都不存在（快速失败）

WHEN 某个 forecast_hour 文件在每个镜像源上都返回 404
THEN 每个镜像源只尝试一次，命令内不等待
AND forecast_cycle status 标记为 `"failed_download"`，error_code = `"HTTP_404"`
AND 已落盘的文件保留，下一次运行按「未完成的 IFS 下载趟次 SHALL 保留已落盘的文件」续传

#### Scenario: 幂等下载

WHEN 调用 `download_plan` 且所有文件已存在且校验和匹配
THEN 返回 `status="already_done"`，不重复下载
AND 对已 `raw_complete` 的周期，校验和以本次命令之前已存的清单所记录的为准
AND 已存清单的内容没有变化时不重写清单文件

#### Scenario: 已完成周期的文件被改动

WHEN 一个 `raw_complete` 周期的某个 raw 文件在完成之后被换成别的字节（大小相同也一样），并再次执行下载命令
THEN 该文件不被信任并重新下载，其余文件不重复下载
AND 清单更新为落盘字节的校验和

#### Scenario: 策略变化后重跑已完成周期

WHEN 当前的 source policy 与一个 `raw_complete` 周期已存清单里的不同，并对该周期执行下载命令
THEN 该周期的文件都不被信任，全部重新下载
AND 清单按新的 policy 写入，再次执行时返回 `status="already_done"`

#### Scenario: 下载重试

WHEN 单个文件下载失败（网络错误）
THEN 在该镜像源上最多重试 `max_retries`（默认 3 次），指数退避（1s, 2s, 4s）
AND 该镜像源的重试用尽后切换到下一个镜像源；所有镜像源都没能给出该文件时才把文件标记为 failed
AND 本次命令内已经用尽过网络重试的镜像源不再重试：之后的每个文件对它只尝试一次

### Requirement: IFS 下载文件校验

系统 SHALL 满足「IFS 下载文件校验」要求。

对已下载的 GRIB2 文件进行完整性校验。

#### Scenario: 校验通过

WHEN 调用 `verify_manifest(manifest)` 且所有文件存在、大小合理、校验和匹配
THEN 返回 `VerificationResult(status="passed")`

#### Scenario: 文件缺失或损坏

WHEN 某文件不存在或校验和不匹配
THEN 返回 `VerificationResult(status="failed", failures=[...])`
AND failures 列出具体文件和失败原因

#### Scenario: 空 GRIB 文件检测

WHEN verify_manifest 发现某 GRIB2 文件 size=0 或无有效 GRIB message
THEN 返回 `VerificationResult(status="failed", failures=[...])`
AND failures 包含 error_code=`"EMPTY_FILE"` 或 `"INVALID_GRIB"`
AND forecast_cycle 不标记为 `"raw_complete"`

---

### Requirement: ECMWF 限流处理

系统 SHALL 满足「ECMWF 限流处理」要求。

适配器正确处理 ECMWF Open Data 各镜像源的速率限制。被限流的镜像源进入冷却；冷却只在本次命令（进程）内有效，下一次运行重新询问每个镜像源。

#### Scenario: HTTP 429 或 503 响应

WHEN 某个镜像源返回 HTTP 429 或 503（不论 reason 文本），且 Retry-After=120
THEN 该镜像源在本次命令内进入冷却，时长取配置的冷却时长与 Retry-After 中较大者
AND 该文件立即改由下一个镜像源下载，命令内不等待
AND 不标记 cycle 为 failed

#### Scenario: 所有镜像源都被限流

WHEN 一个文件的所有镜像源都被限流或处于冷却中
THEN 命令内不等待，立即标记 forecast_cycle status = `"failed_download"`，error_code = `"RATE_LIMITED"`
AND error_message 包含 "rate limited" 和被限流的源列表

### Requirement: 全天无数据处理

系统 SHALL 满足「全天无数据处理」要求。

#### Scenario: 当日所有 4 个周期均不可用

WHEN discover_cycles 对 2026-05-01 发现 00/06/12/18 均不可用
THEN 返回 4 个 CycleDiscovery，available 均为 false
AND 不创建任何 forecast_cycle 或 hydro_run 记录
AND 适配器正常退出，不抛异常

---

### Requirement: IFS Canonical 格式转换

系统 SHALL 满足「IFS Canonical 格式转换」要求。

将 IFS GRIB2 原始数据转换为系统标准 canonical 格式。

#### Scenario: 温度转换（2t → air_temperature_2m）

WHEN 处理 IFS `2t` 变量
THEN 输出 canonical 变量 `air_temperature_2m`，单位 `degC`（K − 273.15）
AND `lineage_json` 记录 `{"unit_conversion": "K_to_C"}`

#### Scenario: 相对湿度计算（2t + 2d → relative_humidity_2m）

WHEN 处理 IFS `2t`（温度）和 `2d`（露点温度）
THEN 先将 K 转为 °C（T = 2t - 273.15, Td = 2d - 273.15）
AND 使用 Magnus 公式计算 RH：`RH = exp((17.625 × Td) / (243.04 + Td)) / exp((17.625 × T) / (243.04 + T))`
AND 输出 canonical 变量 `relative_humidity_2m`，单位 `0-1`，值域 [0, 1]
AND `lineage_json` 记录 `{"derived_from": ["2t", "2d"], "method": "magnus_formula"}`

#### Scenario: 相对湿度数值验证

WHEN IFS 2t=293.15K（20°C），2d=283.15K（10°C）
THEN RH = exp(17.625×10/253.04) / exp(17.625×20/263.04) ≈ 0.525（容差 1e-3）

#### Scenario: 降水转换（tp → prcp_rate_or_amount）

WHEN 处理 IFS `tp`（总降水，累积，单位 m）
THEN 执行累积差分得到步长降水量，单位从 m 转为 mm（× 1000），再按实际步长换算为 mm/day（× 24 / step_hours）
AND 负差分处理按 canonical-conversion「IFS precipitation de-accumulation tolerance follows GRIB quantisation」：噪声界与比较方向（含步长已知时的闭区间边界，#3109）以该 requirement 为准；小于等于噪声界的负差分 → 0（quality_flag=ok）；超出噪声界 → 0（quality_flag=warning_negative_precip）；≥3 连续负值 → error_precip_accumulation
AND `lineage_json` 记录 `{"accumulation_type": "since_cycle", "unit_conversion": "m_to_mm_day", "step_hours": 3}`

#### Scenario: 降水转换数值验证

WHEN IFS tp 在 f003=0.003m，f006=0.006m，step_hours=3
THEN f006 的 canonical 降水 = (0.006 - 0.003) × 1000 × 24 / 3 = 24.0 mm/day
AND unit = `"mm/day"`，quality_flag = `"ok"`

#### Scenario: 辐射转换（ssr + str → net_radiation）

WHEN 处理 IFS `ssr`（净短波辐射）和 `str`（净长波辐射）
THEN 累积 J/m² 差分得到步长能量
AND 转为 W/m²：`Rn = (ssr_step + str_step) / (step_hours × 3600)`
AND `lineage_json` 记录 `{"radiation_method": "direct_net", "components": ["ssr", "str"]}`

#### Scenario: 风速转换（10u + 10v）

WHEN 处理 IFS `10u` 和 `10v`
THEN 输出 `wind_u_10m` 和 `wind_v_10m`，单位 m/s，直接映射
AND forcing 生产阶段合成风速：`wind = sqrt(u² + v²)`

#### Scenario: 气压转换（sp → surface_pressure）

WHEN 处理 IFS `sp`
THEN 输出 `surface_pressure`，单位 Pa，直接映射

#### Scenario: Canonical 产品入库

WHEN 所有变量转换完成
THEN 每个 (variable, forecast_hour) 组合在 `met.canonical_met_product` 中创建记录
AND `source_id` = `"IFS"`，`grid_id` = `"ifs_0p25"`
AND `met.forecast_cycle` status 更新为 `"canonical_ready"`

### Requirement: IFS CLI 入口

系统 SHALL 满足「IFS CLI 入口」要求。

提供命令行入口执行 IFS 数据下载和转换。

#### Scenario: CLI 下载命令

WHEN 执行 `nhms-ifs download --cycle-time 2026050100`
THEN 依次执行 discover → manifest → download → verify
AND 成功后 forecast_cycle status = `"raw_complete"`

#### Scenario: CLI 转换命令

WHEN 执行 `nhms-canonical convert --source-id IFS --cycle-time 2026050100`
THEN 加载 IFS manifest，执行 canonical 转换
AND 成功后 forecast_cycle status = `"canonical_ready"`

### Requirement: IFS 下载的网络读 SHALL 有超时

IFS 下载路径上的每一次网络读（镜像的 `.index`、GRIB 字节范围传输的 HEAD / GET / 响应体、Azure 镜像的 SAS token 获取）SHALL 以 `request_timeout_seconds`（默认 60 s）为上限：对端在这段时间内不发任何数据时，这次读 SHALL 结束等待，而不是无限等待。该上限针对单次读的静默时长，不是整个文件的传输时长。

`.index`、传输前的 HEAD、传输的 GET 与响应体、SAS token 的超时 SHALL 按网络错误处理（进入「下载重试」与「镜像源切换」），SHALL NOT 被当作限流，也 SHALL NOT 让该镜像进入限流冷却。在一个镜像源上的一次下载尝试 SHALL 在第一个没有响应的请求上结束：传输前的 HEAD 每次尝试只发一次，它超时或连接失败时，本次尝试不再发出 HEAD 或 GET。HEAD 得到错误状态码（400 及以上）时不据此分类，改为整文件 GET，由该 GET 的状态码按「IFS 下载的 HTTP 错误 SHALL 按状态码分类」处理。

#### Scenario: 对端发出部分响应体后不再发数据

WHEN 镜像返回响应头和一部分响应体后保持连接但不再发送数据
THEN 这次下载在 `request_timeout_seconds` 量级的时间内以网络错误失败
AND 随后按「下载重试」重试，重试用尽后切换到下一个镜像
AND 该镜像不进入限流冷却

#### Scenario: 响应体分段到达，总时长超过超时值

WHEN 响应体分多段到达，相邻两段的间隔都小于 `request_timeout_seconds`，但整个传输的时长大于它
THEN 下载成功，内容完整

#### Scenario: 多个字节范围的传输在后一个范围上停住

WHEN 一次传输包含多个不相邻的字节范围，第一个范围完整到达，后一个范围的响应体中途不再有数据
THEN 这次下载在 `request_timeout_seconds` 量级的时间内以网络错误失败

#### Scenario: Azure 镜像的 SAS token 获取没有响应

WHEN 选用 Azure 镜像且 SAS token 的请求在 `request_timeout_seconds` 内没有响应
THEN 这次下载以网络错误失败，不无限等待

#### Scenario: 索引能取到而数据对象不响应

WHEN 镜像返回了 `.index`，但对数据对象的 HEAD 不响应
THEN 这次尝试在一个 `request_timeout_seconds` 量级的时间内以网络错误失败
AND 该镜像在这次尝试里只收到一个 HEAD，没有收到数据对象的 GET

#### Scenario: HEAD 返回错误状态码

WHEN 镜像对数据对象的 HEAD 返回 400 及以上的状态码，而 GET 正常
THEN 文件经整文件 GET 下载成功，HEAD 的状态码不被用来分类

### Requirement: 未完成的 IFS 下载趟次 SHALL 保留已落盘的文件

对尚无记录或状态为 `discovered`、`downloading`、`failed_download` 的 cycle，IFS 下载在每个 raw 文件落盘之后 SHALL 把该文件的 key、大小与 sha256，连同 cycle 与本趟下载策略（`source_policy`）的摘要，记录到该 cycle raw 目录下的进度文件 `download-progress.json`。对这样的 cycle，下一趟 SHALL 把满足以下全部条件的已落盘文件视为已完成而不重新下载：进度文件属于同一 source、同一 cycle、同一策略摘要；该文件在进度文件中有记录；文件当前的大小与 sha256 与记录一致。其余文件 SHALL 照常下载。

没有记录、记录与文件不一致、或进度文件不可用（缺失、无法解析、source / cycle / 策略摘要不符）时，对应文件 SHALL 重新下载并覆盖。以其它状态（`raw_complete`、`canonical_ready` 及之后）开始的一趟 SHALL NOT 读取也 SHALL NOT 写入进度文件，其行为不因进度文件而改变；凭 manifest 身份被信任的文件 SHALL NOT 被写成进度记录。文件数按不同的 `local_key` 计（一个预报时次的所有变量共用一个文件）。进度文件写入失败 SHALL NOT 使本来成功的下载失败。

使用了进度文件的一趟，在 cycle 的全部文件都已就位、进入校验之前 SHALL 删除进度文件；此后无论校验通过与否，之后的下载都不再凭它信任文件。删除失败 SHALL NOT 使这一趟失败。

#### Scenario: 中断后续传

WHEN 一趟下载在存好 k 个文件后中断，cycle 停在未完成状态
AND 下一趟以相同的下载策略运行
THEN 这 k 个文件的结果为 `already_done`，下载器只被调用于缺失的文件
AND 随后 `verify_manifest` 通过，cycle 达到 `raw_complete`

#### Scenario: 没有记录或记录不符的文件

WHEN 未完成 cycle 的某个 key 上有文件，但进度文件里没有它的记录，或记录的大小或 sha256 与文件不一致
THEN 该文件被重新下载并覆盖

#### Scenario: 下载策略变化

WHEN 下一趟的 `source_policy` 摘要与进度文件记录的不同
THEN 进度文件整体不被采信，全部文件重新下载

#### Scenario: 文件已落盘但尚未记录时中断

WHEN 一趟下载在某个文件落盘之后、写入其记录之前中断
THEN 下一趟重新下载该文件

#### Scenario: 连续两次中断

WHEN 续传的一趟在存好更多文件后再次中断
THEN 第三趟把前两趟存好的文件都视为已完成

#### Scenario: 进度文件写入失败

WHEN 某个文件已落盘，而随后写进度文件失败
THEN 该文件保留，下载结果仍为 `downloaded`，本趟继续并可达到 `raw_complete`

#### Scenario: 已完成的 cycle 不读取进度文件

WHEN cycle 已是 `raw_complete`，某个 key 上的字节不是可信一趟写下的，而进度文件里恰好有与这些字节相符的记录
THEN 该文件仍被重新下载

#### Scenario: 文件齐全后进度文件被删除

WHEN 一趟下载使 cycle 的全部文件就位并进入校验
THEN 进度文件在校验之前被删除
AND 校验通过时 cycle 达到 `raw_complete`

#### Scenario: 后续阶段失败后重跑下载

WHEN 一个曾经下载完成的 cycle 因转换或更后面的阶段失败而被重新下载
THEN 全部文件重新下载，没有文件凭进度文件被视为已完成

#### Scenario: 校验失败后重跑下载

WHEN 全部文件已就位但校验失败，cycle 为 `failed_download`
THEN 下一趟重新下载全部文件

### Requirement: IFS 下载的 HTTP 错误 SHALL 按状态码分类

IFS 下载与可用性探测 SHALL 只按 HTTP 状态码给错误分类，不论错误来自哪个 HTTP 库，也不看 reason 文本或错误消息文本：404 为文件不存在，403 为该镜像源拒绝访问，429 与 503 为限流（并读取 Retry-After），其它状态码以及没有状态码的错误（超时、连接失败、DNS 失败）为网络错误。404、403、限流和网络错误都 SHALL 让该文件改由下一个镜像源下载；只有网络错误在同一个镜像源上按 `max_retries` 重试；本次命令内已因网络错误排到最后的镜像源除外，它在之后的每个文件上只尝试一次（见「网络重试耗尽的镜像源 SHALL 在本次命令的后续文件中排到最后」）。

Azure 镜像源的 SAS token 请求出错时，不论状态码，SHALL 记为该镜像源的网络错误，SHALL NOT 记为文件不存在、拒绝访问或限流。

所有镜像源都没能给出文件时，记录的 error_code SHALL 按以下顺序取第一个成立的：有镜像源以网络错误结束 → `NETWORK_ERROR`；有镜像源被限流或处于冷却中 → `RATE_LIMITED`；有镜像源返回 404 → `HTTP_404`；否则（全部返回 403）→ `HTTP_403`。

#### Scenario: 一个镜像源返回 403

WHEN 第一个镜像源对某文件返回 403
AND 下一个镜像源有该文件
THEN 第一个镜像源只被请求一次
AND 文件从下一个镜像源下载成功

#### Scenario: 503 的 reason 文本不含限流字样

WHEN 某个镜像源返回 503，reason 为 "Backend Busy" 或为空
THEN 它与 reason 为 "Slow Down" 的 503 一样记为限流，该镜像源进入冷却

#### Scenario: SAS token 请求返回 403

WHEN Azure 镜像源的 SAS token 请求返回 403
THEN 该次失败记为 Azure 镜像源的网络错误，按网络错误重试后切换到下一个镜像源
AND Azure 镜像源不进入限流冷却

#### Scenario: 404 与网络错误混合

WHEN 一个文件在部分镜像源上返回 404，在其余镜像源上以网络错误结束
THEN 记录的 error_code 为 `"NETWORK_ERROR"`，不记为文件不存在

### Requirement: 网络重试耗尽的镜像源 SHALL 在本次命令的后续文件中排到最后

一次 IFS 下载命令内，某个镜像源对一个文件用尽了网络重试（以网络错误结束）之后，本次命令的后续文件 SHALL 先尝试没有发生过这种情况的镜像源（按配置顺序），再按发生的先后尝试这些镜像源；直连的 `ecmwf` 源只要配置了，SHALL 在每个文件的尝试顺序里排在最后，不论它自己是否已被排到最后。已被排到最后的镜像源在之后的每个文件上 SHALL 只尝试一次，不重试、不退避；没有被排到最后的镜像源保持 `1 + max_retries` 次尝试。任何配置的镜像源都 SHALL NOT 被排除：排在它前面的镜像源以 404、403、429 / 503 或网络错误没能给出文件时，它仍会被尝试。这个顺序和尝试次数只活在本次命令内，不写入限流冷却表，不改变 manifest 的 `source_policy`，下一次命令从配置顺序开始。404、403、限流、`cdo` 错误、校验和不匹配、文件过大和对象存储错误 SHALL NOT 改变顺序。没有配置 `ecmwf` 时，顺序里没有固定在最后的镜像源。

代价：一个失效镜像源在整条命令里的尝试数不再有常数上界——它在第一个文件上尝试 `1 + max_retries` 次，之后每个轮到它的文件再尝试一次。排在它前面的镜像源能给出文件时，它不会被问到；云镜像全部失效、只有 `ecmwf` 能给出文件时，第一个文件之后的每个文件先在每个云镜像上各尝试一次；对不响应的镜像，一次尝试等一个读超时（见「IFS 下载的网络读 SHALL 有超时」）。一个 cycle 在一次命令的时限内下不完时，已落盘的文件按「未完成的 IFS 下载趟次 SHALL 保留已落盘的文件」保留，由下一次命令续传。

#### Scenario: 失效镜像只在第一个文件上耗尽重试

- **GIVEN** 两个镜像源，都不是 `ecmwf`，第一个对每次请求都以网络错误结束，第二个正常
- **WHEN** 一次命令下载多个文件
- **THEN** 第一个文件在第一个镜像源上尝试 `1 + max_retries` 次后由第二个镜像源给出
- **AND** 之后的每个文件先问第二个镜像源并由它给出，第一个镜像源不再收到请求

#### Scenario: 排到最后的镜像源仍会被尝试

- **GIVEN** 第一个镜像源已因网络错误排到最后
- **WHEN** 后续某个文件在其余镜像源上都以网络错误结束，而第一个镜像源此时能给出该文件
- **THEN** 该文件由第一个镜像源给出，状态为 `downloaded`

#### Scenario: 排到最后的镜像源每个文件只尝试一次

- **GIVEN** 某个镜像源已因网络错误排到最后
- **WHEN** 后续某个文件轮到它，而它仍以网络错误结束
- **THEN** 它只收到一次尝试，没有重试和退避等待，然后轮到尝试顺序里的下一个镜像源
- **AND** 它之后给出了某个文件时，仍留在排到最后的镜像源里，下一个文件上仍只尝试一次

#### Scenario: 其他失败不改变顺序

- **GIVEN** 某个镜像源对一个文件返回 404、403、429 或 503
- **WHEN** 下载下一个文件
- **THEN** 该镜像源仍在它的配置位置上被尝试（处于限流冷却时按冷却规则跳过）

#### Scenario: 按发生的先后排列

- **GIVEN** 三个镜像源 A、B、C，都不是 `ecmwf`，B 先因网络错误排到最后，之后 A 也因网络错误排到最后
- **WHEN** 下载下一个文件
- **THEN** 尝试顺序为 C、B、A

#### Scenario: 云镜像都失效后 ecmwf 仍然最后

- **GIVEN** 配置顺序为 aws、azure、google、ecmwf，三个云镜像都已因网络错误排到最后
- **WHEN** 下载下一个文件
- **THEN** 先按排后的先后尝试三个云镜像，各一次，最后尝试 ecmwf

#### Scenario: 已被排到最后的 ecmwf 仍然最后

- **GIVEN** 配置顺序为 aws、azure、google、ecmwf，ecmwf 先因网络错误排到最后，之后 aws 也因网络错误排到最后
- **WHEN** 下载下一个文件
- **THEN** 尝试顺序为 azure、google、aws、ecmwf

#### Scenario: 与限流冷却分开

- **GIVEN** 某个镜像源因网络错误排到最后
- **WHEN** 查看限流冷却表和失败文件的错误码
- **THEN** 冷却表里没有该镜像源，它也不被计为限流

#### Scenario: 只在本次命令内有效

- **GIVEN** 上一次命令里某个镜像源被排到最后
- **WHEN** 新的一次命令开始
- **THEN** 镜像源按配置顺序尝试，每个镜像源有 `1 + max_retries` 次尝试，manifest 的 `source_policy` 与之前相同

### Requirement: IFS 下载 SHALL 记录交付每个文件的镜像源

IFS 下载每成功下载一个文件，SHALL 把交付该文件的镜像源的名称、文件的 SHA256 与字节数记入该 cycle 原始目录下的 `delivery.json`（`raw/IFS/{compact_cycle}/delivery.json`），按 `local_key` 一条记录。该文件 SHALL 在 cycle 完成后保留，跨下载趟次合并而不是重写：本趟没有下载的文件，其已有记录 SHALL 原样保留。记录的只是镜像源名称，SHALL NOT 包含解析后的 URL、查询串或任何凭据。

`delivery.json` SHALL NOT 参与任何信任、就绪或校验判定，SHALL NOT 进入 manifest、`source_policy` 或 `source_object_identity`：同一配置、同样的文件内容下，不论文件由哪个镜像源交付，manifest 与其摘要 SHALL 相同。读或写 `delivery.json` 失败 SHALL 只记 warning（一趟里读、写各至多一条），SHALL NOT 改变任何文件的下载结果或 cycle 状态，SHALL NOT 删除已落盘的文件；对象存储读不出来的 `delivery.json` SHALL NOT 被覆盖。记录 SHALL NOT 依赖进度文件：已完成的 cycle 因文件缺失或为空而重新下载它时同样记录。

一条记录的 SHA256 与盘上文件不同时，该记录已过期，读取方 SHALL 忽略它。下载命令的成功输出 SHALL 带上本趟按镜像源统计的下载文件数（按文件计，不按 manifest 条目计）。

#### Scenario: 由后备镜像源交付

- **GIVEN** 排在前面的镜像源对一个文件返回 404、403、网络错误，或正处于限流冷却
- **WHEN** 后面的镜像源给出了该文件
- **THEN** `delivery.json` 里该文件的记录写的是给出文件的那个镜像源，以及所下载字节的 SHA256 与字节数

#### Scenario: cycle 完成后记录仍在

- **WHEN** 一个 cycle 的全部文件下载完成
- **THEN** 进度文件被删除，`delivery.json` 保留，每个由本系统下载的文件有一条记录

#### Scenario: 续传时保留之前的记录

- **GIVEN** 上一趟下载了部分文件后中断，`delivery.json` 里已有这些文件的记录
- **WHEN** 下一趟只下载其余文件
- **THEN** 之前的记录原样保留，新下载的文件各添一条记录

#### Scenario: 不改变 manifest 与摘要

- **GIVEN** 同一 cycle、同一配置
- **WHEN** 文件由不同的镜像源交付，交付的字节相同
- **THEN** `manifest.json` 与 `source_object_identity` 相同

#### Scenario: 记录写入失败

- **WHEN** 写 `delivery.json` 失败
- **THEN** 记一条 warning，本趟不再记录
- **AND** 文件照常下载，cycle 状态照常为 `raw_complete`，已落盘的文件不被删除

#### Scenario: 已有的 delivery.json 读不出来

- **WHEN** 读取已有的 `delivery.json` 时对象存储报错
- **THEN** 记一条 warning，本趟不写 `delivery.json`，原文件不被覆盖

#### Scenario: 下载命令输出按镜像源的计数

- **WHEN** 一次下载命令成功结束
- **THEN** 输出的 JSON 带有本趟每个镜像源交付的文件数；没有下载任何文件时为空对象

#### Scenario: 已完成的 cycle 重新下载一个文件

- **GIVEN** 一个 `raw_complete` 的 cycle，其中一个文件在盘上缺失或为空
- **WHEN** 下载命令重新下载该文件
- **THEN** `delivery.json` 里该文件的记录被替换为这次交付它的镜像源，其它文件的记录不变

### Requirement: IFS 下载进程 SHALL NOT 向 stderr 写传输进度条

IFS 下载路径上单个数据 URL（一个或多个字节范围）的传输 SHALL NOT 向 stderr 写下载库的进度条。进度条的描述取自下载 URL 的文件名部分，Azure 镜像的 URL 带 SAS query，这一行不以 scheme 或 `/` 开头，下游的脱敏认不出它；下载是无人值守的，进度条没有读者。生产路径每个请求只有一个数据 URL；一次请求含多个 URL 时，下载库的外层仍会写一行以 `<multiple>` 为描述、不含 URL 的进度条，本要求不覆盖。传输的请求序列、落盘字节、重试与镜像切换、stdout 的 JSON 不因此改变。

#### Scenario: Azure 形态的 URL 成功下载

WHEN 一个带 SAS query 的数据 URL 被成功下载
THEN 进程的 stderr 里没有进度条行，也没有该 query 的任何参数值
AND 落盘字节与请求的范围一致

#### Scenario: 传输失败

WHEN 一个带 SAS query 的数据 URL 的 HEAD 正常应答，而数据 GET 返回 503
THEN 这次尝试按限流失败，进程的 stderr 里没有进度条行
