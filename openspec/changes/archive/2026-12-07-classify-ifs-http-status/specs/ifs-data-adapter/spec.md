## MODIFIED Requirements

### Requirement: IFS GRIB2 下载

系统 SHALL 满足「IFS GRIB2 下载」要求。

从 ECMWF Open Data 下载 GRIB2 文件到本地对象存储。一个文件在一次命令内对每个镜像源只尝试一轮，命令内不轮询等待；所有镜像源都没能给出该文件时，本次下载立即失败，由下一次定时运行重试。

#### Scenario: 正常下载全部文件

WHEN 调用 `download_plan(manifest)` 且所有文件可用
THEN 所有 GRIB2 文件写入 `raw/IFS/{compact_cycle}/` 目录
AND 每个文件计算 SHA256 校验和
AND `met.forecast_cycle` status 更新为 `"raw_complete"`

#### Scenario: 镜像源切换

WHEN 主源（ecmwf）下载失败
THEN 自动切换到 fallback 源（aws → azure → google）
AND 切换行为记录到日志

#### Scenario: 文件暂时不可用（轮询等待）

WHEN 某个 forecast_hour 文件在每个镜像源上都返回 404
THEN 每个镜像源只尝试一次，命令内不等待
AND forecast_cycle status 标记为 `"failed_download"`，error_code = `"HTTP_404"`
AND 已落盘的文件保留，下一次运行按「未完成的 IFS 下载趟次 SHALL 保留已落盘的文件」续传

#### Scenario: 幂等下载

WHEN 调用 `download_plan` 且所有文件已存在且校验和匹配
THEN 返回 `status="already_done"`，不重复下载

#### Scenario: 下载重试

WHEN 单个文件下载失败（网络错误）
THEN 最多重试 `max_retries`（默认 3 次），指数退避（1s, 2s, 4s）
AND 全部重试失败后标记该文件为 failed

### Requirement: ECMWF 限流处理

系统 SHALL 满足「ECMWF 限流处理」要求。

适配器正确处理 ECMWF Open Data 各镜像源的速率限制。被限流的镜像源进入冷却；冷却只在本次命令（进程）内有效，下一次运行重新询问每个镜像源。

#### Scenario: HTTP 429 响应

WHEN 某个镜像源返回 HTTP 429 或 503（不论 reason 文本），且 Retry-After=120
THEN 该镜像源在本次命令内进入冷却，时长取配置的冷却时长与 Retry-After 中较大者
AND 该文件立即改由下一个镜像源下载，命令内不等待
AND 不标记 cycle 为 failed

#### Scenario: 持续限流

WHEN 一个文件的所有镜像源都被限流或处于冷却中
THEN 命令内不等待，立即标记 forecast_cycle status = `"failed_download"`，error_code = `"RATE_LIMITED"`
AND error_message 包含 "rate limited" 和被限流的源列表

## ADDED Requirements

### Requirement: IFS 下载的 HTTP 错误 SHALL 按状态码分类

IFS 下载与可用性探测 SHALL 只按 HTTP 状态码给错误分类，不论错误来自哪个 HTTP 库，也不看 reason 文本或错误消息文本：404 为文件不存在，403 为该镜像源拒绝访问，429 与 503 为限流（并读取 Retry-After），其它状态码以及没有状态码的错误（超时、连接失败、DNS 失败）为网络错误。404、403、限流和网络错误都 SHALL 让该文件改由下一个镜像源下载；只有网络错误在同一个镜像源上按 `max_retries` 重试。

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
