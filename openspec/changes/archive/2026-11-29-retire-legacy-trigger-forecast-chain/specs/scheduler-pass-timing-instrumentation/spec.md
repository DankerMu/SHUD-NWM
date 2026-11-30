## MODIFIED Requirements

### Requirement: python-time and slurm-wait attribution is direct-measured, never inferred

`slurm_wait_ms` at every layer SHALL be measured by wrapping the Slurm-boundary calls named here in a timing span: on the cycle-stage path (`chain_stage_execution.submit_and_wait_cycle_stage`, `submit_array_stage`, `resume_cycle_stage`) both the gateway submit call — `slurm_client.submit_job(...)` or `submit_job_array(...)`, which covers a job that is already terminal at submit — and the call to `poll_cycle_stage_until_terminal(...)` (covers the non-terminal-then-poll path); inside `scheduler_runtime._run_restart_reconcile` the `sacct` `run_restart_reconcile` subprocess call. `slurm_wait_ms` SHALL NOT be derived by subtracting other durations from `total_wall_ms`. A stage that makes no gateway call records `0`.

The wraps read the collector and the stage span from the per-thread context a scheduler pass binds; with none bound they do nothing, and they SHALL NOT change what the wrapped call returns or raises.

#### Scenario: Slurm-wait split is trustworthy under stubbed gateway (poll branch)

- **WHEN** a test drives `orchestrate_cycle` with a gateway stub whose submit call returns a non-terminal status and whose status call sleeps a known time before returning a terminal one, and with a known delay in the post-stage hook
- **THEN** the emitted `slurm_wait_ms` for that stage is at least 0.9 × the time the gateway calls took
- **AND** the hook delay is in `python_time_ms` and not in `slurm_wait_ms`
- **AND** given a recorded interval of 100 ms and no other work, the collector reports `slurm_wait_ms` within [90, 150] ms and `dispatch_ms` under 50 ms.

#### Scenario: Slurm-wait split is trustworthy under stubbed gateway (already-terminal fast path)

- **WHEN** a test drives `orchestrate_cycle` with a gateway stub whose submit call sleeps a known time before returning a **terminal** status (so the terminal poll makes no status call and control follows the already-terminal-on-submit fast path)
- **THEN** the emitted `slurm_wait_ms` for that stage is at least 0.9 × that time (attributed to the `submit_sbatch` sub-span)
- **AND** `poll_until_terminal_ms` is `0.0` on that stage's candidate records.
