## ADDED Requirements

### Requirement: IFS 下载的网络读 SHALL 有超时

IFS 下载路径上的每一次网络读（镜像的 `.index`、GRIB 字节范围传输的 HEAD / GET / 响应体、Azure 镜像的 SAS token 获取）SHALL 以 `request_timeout_seconds`（默认 60 s）为上限：对端在这段时间内不发任何数据时，这次读 SHALL 结束等待，而不是无限等待。该上限针对单次读的静默时长，不是整个文件的传输时长。

`.index`、传输的 GET 与响应体、SAS token 的超时 SHALL 按网络错误处理（进入「下载重试」与「镜像源切换」），SHALL NOT 被当作限流，也 SHALL NOT 让该镜像进入限流冷却。传输前的 HEAD 探测超时不单独算作失败：下载库此时改为整文件 GET，该 GET 及其响应体读取同样受此上限约束。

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
