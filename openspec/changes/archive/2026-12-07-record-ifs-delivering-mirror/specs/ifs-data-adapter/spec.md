## ADDED Requirements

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
