# Where the no-progress circuit's warning line lands (#3443)

Read-only, the compute control host (`w3`), production user, 2026-11-29T01:05Z–02:17Z. Nothing was
changed on the host.

## What was read

| Read | Result |
|---|---|
| the loaded unit, `systemctl --user cat nhms-compute-scheduler.service` | `StandardOutput=append:…/scheduler/logs/nhms-compute-scheduler.log`, `StandardError=append:…/scheduler/logs/nhms-compute-scheduler.err` (the tracked `infra/systemd/node22/nhms-compute-scheduler.service`; the drift probe of 2026-11-28 read it `same`) |
| `nhms-compute-scheduler.err` | 5413 lines, 2359 of them with `SCHEDULER_NO_PROGRESS_CIRCUIT_OPEN`; last modified 2026-11-22T06:44:06Z; the lines carry no timestamp; the last token line names `last=scheduler_2026111014_…` |
| `nhms-compute-scheduler.log` | live (last modified within the minute of each pass), 0 token lines; it holds the pass-timing JSON lines and, at the end of each pass, one summary JSON line whose `passes[0].status` is the pass's terminal status |
| `journalctl --user -u nhms-compute-scheduler.service --since -24h`, lines with `SCHEDULER_NO_PROGRESS_CIRCUIT` | 0; the unit's journal holds only the user manager's Starting / Finished / Consumed lines |
| `journalctl -u nhms-compute-scheduler.service --since -24h` (no `--user`) | `-- No entries --` |
| the newest pass evidence, `no_progress_circuit` | `open: 0`, `tracked: 0`, `threshold: 3` |

## What it shows

- Nothing the scheduler prints reaches the journal on this host. A check that greps the journal for the
  token is empty whether the circuit is open or not.
- Every token line in `.err` was written before the 2026-11-23 cutover, on the retired node-22 host; the
  file came along with the workspace. Nothing at all has been written to the scheduler's stderr file
  since the cutover.
- The circuit has not opened on `w3` since the cutover, so the token has not been emitted there. That
  it lands in `.err` on `w3` is therefore **an inference** from the loaded unit, the code (a
  `logging` warning with no handler configured, which goes to stderr) and the pre-cutover lines in the
  same file. It is not an observation.
- The old tail of `.err` reads like current output if the file's modification time is not checked
  first: on 2026-11-28 its last lines (a state-index capacity warning from 2026-11-22) were taken for
  warnings of the day.
