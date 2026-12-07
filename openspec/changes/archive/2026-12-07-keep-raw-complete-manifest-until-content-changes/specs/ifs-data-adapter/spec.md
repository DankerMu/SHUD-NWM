## MODIFIED Requirements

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
