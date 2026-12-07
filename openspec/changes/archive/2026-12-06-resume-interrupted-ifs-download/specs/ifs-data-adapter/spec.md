## ADDED Requirements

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
