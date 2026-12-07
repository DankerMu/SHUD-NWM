## ADDED Requirements

### Requirement: 网络重试耗尽的镜像源 SHALL 在本次命令的后续文件中排到最后

一次 IFS 下载命令内，某个镜像源对一个文件用尽了网络重试（以网络错误结束）之后，本次命令的后续文件 SHALL 先尝试没有发生过这种情况的镜像源（按配置顺序），再按发生的先后尝试这些镜像源。任何配置的镜像源都 SHALL NOT 被排除：其余镜像源以 404、403、429 / 503 或网络错误没能给出文件时，它仍会被尝试。这个顺序只活在本次命令内，不写入限流冷却表，不改变 manifest 的 `source_policy`，下一次命令从配置顺序开始。404、403、限流、`cdo` 错误、校验和不匹配、文件过大和对象存储错误 SHALL NOT 改变顺序。配置顺序里排在末位的直连 `ecmwf` 源只是配置顺序的一部分：它没有被排到最后时，先于已被排到最后的镜像源被尝试。

#### Scenario: 失效镜像只在第一个文件上耗尽重试

- **GIVEN** 两个镜像源，第一个对每次请求都以网络错误结束，第二个正常
- **WHEN** 一次命令下载多个文件
- **THEN** 第一个文件在第一个镜像源上尝试 `1 + max_retries` 次后由第二个镜像源给出
- **AND** 之后的每个文件先问第二个镜像源并由它给出，第一个镜像源不再收到请求

#### Scenario: 排到最后的镜像源仍会被尝试

- **GIVEN** 第一个镜像源已因网络错误排到最后
- **WHEN** 后续某个文件在其余镜像源上都以网络错误结束，而第一个镜像源此时能给出该文件
- **THEN** 该文件由第一个镜像源给出，状态为 `downloaded`

#### Scenario: 其他失败不改变顺序

- **GIVEN** 某个镜像源对一个文件返回 404、403、429 或 503
- **WHEN** 下载下一个文件
- **THEN** 该镜像源仍在它的配置位置上被尝试（处于限流冷却时按冷却规则跳过）

#### Scenario: 按发生的先后排列

- **GIVEN** 三个镜像源 A、B、C，B 先因网络错误排到最后，之后 A 也因网络错误排到最后
- **WHEN** 下载下一个文件
- **THEN** 尝试顺序为 C、B、A

#### Scenario: 云镜像都失效后先问 ecmwf

- **GIVEN** 配置顺序为 aws、azure、google、ecmwf，三个云镜像都已因网络错误排到最后
- **WHEN** 下载下一个文件
- **THEN** 先尝试 ecmwf，再按排后的先后尝试三个云镜像

#### Scenario: 与限流冷却分开

- **GIVEN** 某个镜像源因网络错误排到最后
- **WHEN** 查看限流冷却表和失败文件的错误码
- **THEN** 冷却表里没有该镜像源，它也不被计为限流

#### Scenario: 只在本次命令内有效

- **GIVEN** 上一次命令里某个镜像源被排到最后
- **WHEN** 新的一次命令开始
- **THEN** 镜像源按配置顺序尝试，manifest 的 `source_policy` 与之前相同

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

WHEN 排在前面的镜像源以 404、403、429 / 503 或网络错误没能给出文件
THEN 切换到尝试顺序里的下一个镜像源；尝试顺序是配置顺序（默认 aws → azure → google → ecmwf；直连的 ecmwf 只要配置了就固定在配置顺序末位），本次命令内已因网络错误排到最后的镜像源按「网络重试耗尽的镜像源 SHALL 在本次命令的后续文件中排到最后」后移
AND 由网络错误、403 或 429 / 503 响应引起的切换记录到日志

#### Scenario: 文件在所有镜像源上都不存在（快速失败）

WHEN 某个 forecast_hour 文件在每个镜像源上都返回 404
THEN 每个镜像源只尝试一次，命令内不等待
AND forecast_cycle status 标记为 `"failed_download"`，error_code = `"HTTP_404"`
AND 已落盘的文件保留，下一次运行按「未完成的 IFS 下载趟次 SHALL 保留已落盘的文件」续传

#### Scenario: 幂等下载

WHEN 调用 `download_plan` 且所有文件已存在且校验和匹配
THEN 返回 `status="already_done"`，不重复下载

#### Scenario: 下载重试

WHEN 单个文件下载失败（网络错误）
THEN 在该镜像源上最多重试 `max_retries`（默认 3 次），指数退避（1s, 2s, 4s）
AND 该镜像源的重试用尽后切换到下一个镜像源；所有镜像源都没能给出该文件时才把文件标记为 failed
