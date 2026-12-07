# Ask the direct `ecmwf` source last, and a mirror that already exhausted its retries once per file

Issue #3554 (follow-up of #3535). Owner decisions, 2026-12-07:

1. "ecmwf 永远最后" — the directly served, connection-capped `ecmwf` source is the last mirror asked for every file, also when cloud mirrors have been moved behind it by #3535's rule.
2. After being told what the literal reading costs (three cloud mirrors stuck in read timeouts: about 12 minutes per file, about 10.6 hours for 53 files, more than the runner's six hours): "ecmwf 最后，已失效镜像只试 1 次" — a mirror that has already exhausted its network retries in this command is asked once per later file, without retries. Still no mirror is excluded.

## Why

#3535 (PR #3541) treats the `ecmwf` pin as part of the configured order only: an unlisted `ecmwf` is tried before every listed mirror, so once the three cloud mirrors have failed with network errors, every remaining file of the command asks `ecmwf` first. The owner wants `ecmwf` to stay the last resort. Read literally, that makes every later file pay `1 + max_retries` attempts on each dead cloud mirror before `ecmwf` gets its turn, which does not finish inside the runner's command limit; the second decision removes the retries on mirrors that have already shown they do not answer.

## What changes

- **Order.** For each file `_download_entry` walks: the mirrors that are not listed, in configured order; then the listed mirrors, in the order they were listed; and `ecmwf`, if it is configured, at the very end whether it is listed or not. With no `ecmwf` configured the walk is exactly #3535's.
- **Attempts.** A mirror that is on the list when its turn comes gets one attempt for that file: one call of the downloader, no retry, no backoff. A mirror that is not listed keeps `1 + max_retries` attempts. The rule applies to every listed mirror, a listed `ecmwf` included.
- Everything else of #3535 stays: what lists a mirror, that nothing un-lists it inside the command, that nothing is excluded, that the list lives in the instance and is separate from the rate-limit cooldown, the one WARNING per listing.
- Spec `ifs-data-adapter`: the requirement「网络重试耗尽的镜像源 SHALL 在本次命令的后续文件中排到最后」is rewritten for the two rules (its `ecmwf` sentence reversed, the scenario「云镜像都失效后先问 ecmwf」replaced, the scenario「失效镜像只在第一个文件上耗尽重试」narrowed, one scenario added for the single attempt). In「IFS GRIB2 下载」the scenario「下载重试」says that a listed mirror is not retried. In「IFS 下载的 HTTP 错误 SHALL 按状态码分类」the sentence "only network errors are retried on the same mirror" gets the same exception.

## Cost, stated because it is a consequence of the decisions and not a defect

- #3535's bound "a dead mirror costs `1 + max_retries` attempts per command" now reads: `1 + max_retries` attempts on the first file it is asked for, then **one attempt on every later file that the mirrors ahead of it did not deliver**. With a healthy unlisted cloud mirror ahead of it that is still zero.
- When every cloud mirror is listed and only `ecmwf` delivers, each later file pays one attempt per cloud mirror first. What one attempt on a dead mirror costs depends on how the mirror is dead (`request_timeout_seconds` is 60 s):
  - Nothing answers, the index request included: one timeout per attempt. 3 minutes per later file, about 2.7 hours for a 53-file cycle. This is the figure the owner was given.
  - The index answers and the data object does not (measured in the code review with a local server): one attempt waits three timeouts in a row — the download library sends a HEAD, swallows its timeout, sends a second HEAD, then the GET. 9 minutes per later file and about 36 minutes for the first file; a 53-file cycle needs about 8.4 hours, **more than the runner's 21600 s command limit**. The pass is cut by the runner after about 36 files; the files on disk are kept (#3533) and the next pass downloads the rest, paying the first-file retries again. The cycle completes in two passes instead of one.
  - Under #3535's rule both cases cost nothing after the first file, because `ecmwf` was asked first; under the literal "ecmwf last" without the single attempt they cost four times the figures above.
- Both cases are longer than the #3534 probe's default run-time maximum (90 minutes): once that probe's timer is installed, such a pass raises its run-too-long alert. That is the intended reading — every cloud mirror is down.
- A listed mirror that has recovered is still asked only once per file, and stays behind the unlisted ones, until the command ends. If it is the only mirror that can deliver, one transient error on it fails the file and ends the pass; the next timer run starts with an empty list.

## Must preserve

- No exclusion: every mirror of `config.sources()` is walked for every file unless it is cooling or an earlier mirror delivered.
- The rate-limit cooldown (table, duration, `Retry-After`, skip of a cooling mirror, cooling counts as rate limited); a network failure writes nothing to it.
- What lists a mirror (only `_download_with_retries` ending in `NetworkDownloadError`), no re-admission, the WARNING and its fixed phrase, one per mirror per instance.
- `config.sources()`, `source_policy_identity`, the manifest's `source_policy` and digest — in particular `max_retries` in the identity is unchanged; the single attempt is not a configuration value.
- The final-error table of #3536; the progress file of #3533; discovery (`_discover_cycle_availability` neither reads nor writes the list, and still probes in configured order with its own attempt rules).
- A mirror set without `ecmwf`: the walk is #3535's.

## Out of scope

- Excluding `ecmwf` or any mirror; changing `config.sources()`; the cooldown; `max_retries`, the backoff, `request_timeout_seconds`; the runner's command limit; GFS; the CLI's result JSON; deploying to node-27.

## Triage

```text
Issue type: behaviour change (failure-path order and attempt count), owner-decided
Fixture level: compact
Upstream suggested level: compact
Blast radius: a mirror is no longer asked (exclusion); an unlisted mirror loses its retries; `ecmwf` is asked before a cloud mirror; the single attempt leaks into the identity or the cooldown; attempt accounting (`retry_count`) drifts.
Selected risk packs: Error handling / partial outputs; Legacy compatibility; Documentation (reasons in tasks.md)
Evidence floor: tasks.md section 3
```
