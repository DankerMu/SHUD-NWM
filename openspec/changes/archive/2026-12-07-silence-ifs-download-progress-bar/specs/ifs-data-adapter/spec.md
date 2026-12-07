## ADDED Requirements

### Requirement: IFS 下载进程 SHALL NOT 向 stderr 写传输进度条

IFS 下载路径上单个数据 URL（一个或多个字节范围）的传输 SHALL NOT 向 stderr 写下载库的进度条。进度条的描述取自下载 URL 的文件名部分，Azure 镜像的 URL 带 SAS query，这一行不以 scheme 或 `/` 开头，下游的脱敏认不出它；下载是无人值守的，进度条没有读者。生产路径每个请求只有一个数据 URL；一次请求含多个 URL 时，下载库的外层仍会写一行以 `<multiple>` 为描述、不含 URL 的进度条，本要求不覆盖。传输的请求序列、落盘字节、重试与镜像切换、stdout 的 JSON 不因此改变。

#### Scenario: Azure 形态的 URL 成功下载

WHEN 一个带 SAS query 的数据 URL 被成功下载
THEN 进程的 stderr 里没有进度条行，也没有该 query 的任何参数值
AND 落盘字节与请求的范围一致

#### Scenario: 传输失败

WHEN 一个带 SAS query 的数据 URL 的 HEAD 正常应答，而数据 GET 返回 503
THEN 这次尝试按限流失败，进程的 stderr 里没有进度条行
