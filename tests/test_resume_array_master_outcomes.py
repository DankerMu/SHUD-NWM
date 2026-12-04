"""A resumed array stage settles a failed or cancelled master in the pass that observes it (#3507).

Fixture: ``openspec/changes/settle-resumed-array-master-outcomes`` (requirement in
``specs/partial-success-handling/spec.md``).  For an array stage other than the forecast
cohort stage (forcing, parse, state_save_qc), resumed from a row bound to a Slurm job, a
``failed`` master is aggregated per task in the task order the row recorded, a ``cancelled``
master is written ``cancelled`` without aggregation or retry, and anything carrying
``SLURM_JOB_TIMEOUT`` is not aggregated.

Seams: a real ``FileOrchestrationJournalRepository`` and, where the scenario is about the
retry decision, a real ``FileJournalRetryService``; only the Slurm runtime is a double (and,
for the immediate forcing submit reconcile, the ``sacct`` / ``scontrol`` stdout it reads).
The double's per-task results carry a status and no error code, as the gateway's do, so a
failed task's code is the aggregation's fallback ``NODE_FAILURE``; the master carries the
code the Slurm state mapping gives (``SLURM_JOB_FAILED`` unless a test says otherwise).
Rows are seeded the way production writes them:

* a bound ``running`` row: pass 1 runs the real stage loop, the gateway reports the job
  ``running`` once and its status endpoint then stays down until the deadline
  (``SLURM_STATUS_QUERY_UNAVAILABLE``, #2570 A) -- the reservation recorded the row's
  ``cohort_members`` and the bind its Slurm id;
* a row restart reconcile settled: the real ``reconcile_inflight_jobs`` over Slurm
  accounting that reports the master FAILED / CANCELLED;
* a row a fresh submission left ``partially_failed``: pass 1 runs the real stage loop
  without a retry service.

Reachability.  Admission (``orchestrate_cycle``'s active-orchestration check) refuses a
cohort whose row is still ``running`` (``PIPELINE_ALREADY_ACTIVE``).  In production the
branches that poll a bound master on resume are reached only by forcing, through the
immediate submit reconcile that binds an ambiguous submission in the same pass (driven
here through ``orchestrate_cycle``); parse and state_save_qc reach the resume only with
rows restart reconcile already made terminal (driven here through ``orchestrate_cycle``).
The tests that poll a bound parse / state_save_qc master drive the stage loop behind
admission (``_run_cycle_chain``) or ``_resume_cycle_stage`` directly: they cover the code
path, not a production entry.
"""

from __future__ import annotations

import json
import time
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from services.orchestrator.chain import CycleOrchestrationContext, OrchestratorError
from services.orchestrator.chain_config import SlurmClientError
from services.orchestrator.chain_runtime_utils import _cycle_orchestration_run_id, _restart_stage_from_basins
from services.orchestrator.file_orchestration_journal import (
    FileJournalRetryService,
    FileOrchestrationJournalRepository,
)
from services.orchestrator.reconcile import SacctRecord, reconcile_inflight_jobs
from services.orchestrator.retry import RetryConfig
from tests.test_orchestration_chain import FakeCycleSlurmClient, _basins, _orchestrator

_CYCLE = "2026050100"
_CYCLE_ID = f"gfs_{_CYCLE}"
_CYCLE_TIME = datetime(2026, 5, 1, tzinfo=UTC)
_RUN_ID = f"cycle_gfs_{_CYCLE}_resume_fixture"
_BOUND_SLURM_ID = "2001"
# The double's first job: submitted 00:00, running 00:01, terminal 00:02.
_GATEWAY_FINISHED_AT = "2026-05-01T00:02:00Z"
# What the Slurm state mapping gives a plain non-zero exit (``map_slurm_error_code``).
_MASTER_CODE = "SLURM_JOB_FAILED"
# The aggregation's code for a failed task that carries none of its own.
_FALLBACK_CODE = "NODE_FAILURE"
_ARRAY_STAGES = ["forcing", "parse", "state_save_qc"]
_DOWNSTREAM_ARRAY_STAGES = ["parse", "state_save_qc"]


def _job_id(stage: str) -> str:
    return f"job_{_RUN_ID}_{stage}"


class _Gateway(FakeCycleSlurmClient):
    """The Slurm runtime double.

    Adds what the shared double cannot report: a status endpoint outage (to leave a row
    bound and ``running``), a ``cancelled`` master, per-task accounting that fails with the
    production client error, a submission whose response is lost after the gateway
    accepted it, and a log of every gateway call.  ``task_error_code_by_stage`` puts a code
    on failed tasks; the real gateway never does, and only the test that shows a task's
    own code wins uses it.
    """

    def __init__(
        self,
        *,
        cancelled_stages: set[str] | None = None,
        task_error_code_by_stage: dict[str, str] | None = None,
        task_accounting_unavailable_stages: set[str] | None = None,
        lose_first_submission_of: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.cancelled_stages = cancelled_stages or set()
        self.task_error_code_by_stage = task_error_code_by_stage or {}
        self.task_accounting_unavailable_stages = task_accounting_unavailable_stages or set()
        self.lose_first_submission_of = lose_first_submission_of
        self.status_endpoint_down = False
        self.status_query_failed = False
        self.task_result_reads: list[str] = []
        self.calls: list[tuple[str, str]] = []

    def submit_job_array(self, job_type: str, **kwargs: Any) -> dict[str, Any]:
        accepted = super().submit_job_array(job_type, **kwargs)
        if kwargs["stage_name"] == self.lose_first_submission_of:
            self.lose_first_submission_of = None
            raise OrchestratorError("SLURM_GATEWAY_UNAVAILABLE", "the response was lost after Gateway acceptance")
        return accepted

    def get_job_status(self, job_id: str) -> dict[str, Any]:
        self.calls.append(("get_job_status", job_id))
        if self.status_endpoint_down and self.poll_counts[job_id] >= 1:
            self.status_query_failed = True
            raise ConnectionError("gateway status endpoint unreachable")
        job = super().get_job_status(job_id)
        if job["stage"] in self.cancelled_stages and job["status"] in {"failed", "succeeded"}:
            # The gateway reports a master CANCELLED (no error code) when no task failed
            # and at least one was cancelled.
            stored = self.jobs[job_id]
            stored.update({"status": "cancelled", "exit_code": 0, "error_code": None, "error_message": None})
            job = dict(stored)
        return job

    def get_array_task_results(self, job_id: str) -> list[dict[str, Any]]:
        self.calls.append(("get_array_task_results", job_id))
        self.task_result_reads.append(job_id)
        stage = self.jobs[job_id]["stage"]
        if stage in self.task_accounting_unavailable_stages:
            raise SlurmClientError("SLURM_GATEWAY_UNAVAILABLE", "Slurm Gateway request failed: connection reset")
        results = super().get_array_task_results(job_id)
        code = self.task_error_code_by_stage.get(stage)
        if code is not None:
            for task in results:
                if task["status"] != "succeeded":
                    task["error_code"] = code
        return results

    def fetch_logs(self, job_id: str) -> dict[str, Any]:
        self.calls.append(("fetch_logs", job_id))
        return super().fetch_logs(job_id)


def _failing(stage: str, **kwargs: Any) -> _Gateway:
    """A double whose master for ``stage`` fails with the Slurm state mapping's code."""

    return _Gateway(fail_stage=stage, error_code_by_stage={stage: _MASTER_CODE}, **kwargs)


def _failing_once(stage: str, first: list[str], **kwargs: Any) -> _Gateway:
    """The first master of ``stage`` fails with ``first`` task results; the retry of its
    not-succeeded tasks succeeds."""

    retried = ["succeeded"] * sum(1 for status in first if status != "succeeded")
    return _Gateway(
        failures_before_success_by_stage={stage: 1},
        error_code_by_stage={stage: _MASTER_CODE},
        array_results_by_stage={stage: [first, retried]},
        **kwargs,
    )


def _cohort_basins(stage: str, order: tuple[int, ...]) -> list[dict[str, Any]]:
    basins = []
    for index in order:
        basin = _basins(index + 1)[index]
        basin.update(
            {
                "run_id": f"fcst_gfs_{_CYCLE}_model_{index}",
                "candidate_id": f"gfs:2026-05-01T00:00:00Z:model_{index}:forecast_gfs_deterministic",
                "orchestration_run_id": _RUN_ID,
                "restart_stage": stage,
                "state_evidence": {"restart_stage": stage},
                "model_package_uri": f"s3://nhms/models/model_{index}.tar",
                "model_package_checksum": f"sha256:model-{index}",
            }
        )
        basins.append(basin)
    return basins


def _row(repository: FileOrchestrationJournalRepository, job_id: str) -> dict[str, Any]:
    reader = FileOrchestrationJournalRepository(repository.root)
    rows = {row["job_id"]: row for row in reader.query_pipeline_jobs_by_cycle(_CYCLE_ID)}
    return rows[job_id]


def _durable_log_uri(repository: FileOrchestrationJournalRepository, job_id: str) -> Any:
    """The row's log reference as stored (the public row view redacts object URIs)."""

    reader = FileOrchestrationJournalRepository(repository.root)
    rows = {row["job_id"]: row for row in reader.iter_publication_pipeline_jobs_by_cycle(_CYCLE_ID)}
    return rows[job_id].get("log_uri")


def _job_ids(repository: FileOrchestrationJournalRepository) -> set[str]:
    reader = FileOrchestrationJournalRepository(repository.root)
    return {row["job_id"] for row in reader.query_pipeline_jobs_by_cycle(_CYCLE_ID)}


def _events(repository: FileOrchestrationJournalRepository, entity_id: str) -> list[dict[str, Any]]:
    events = []
    for path in sorted(Path(repository.root).rglob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            payload = record.get("payload") or {}
            if record.get("record_type") == "pipeline_event" and payload.get("entity_id") == entity_id:
                events.append(payload)
    return events


def _status_changes(repository: FileOrchestrationJournalRepository, entity_id: str) -> list[tuple[Any, Any]]:
    return [
        (event.get("status_from"), event.get("status_to"))
        for event in _events(repository, entity_id)
        if event.get("event_type") == "status_change"
    ]


def _task_models(submission: dict[str, Any]) -> list[str]:
    return [str(task["model_id"]) for task in submission["tasks"]]


def _seed_bound_running_row(
    tmp_path: Path,
    stage: str,
    client: _Gateway,
    order: tuple[int, ...] = (0, 1, 2),
) -> FileOrchestrationJournalRepository:
    """Pass 1: submitted, polled ``running`` once, then the status endpoint stays down.

    The poll deadline is wall clock; the clock jumps past it once a status query has
    failed, so a slow first poll cannot turn the outage into the timeout write (#1613).
    """

    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    real_monotonic = time.monotonic
    client.status_endpoint_down = True
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            time, "monotonic", lambda: real_monotonic() + (10_000.0 if client.status_query_failed else 0.0)
        )
        first = _orchestrator(tmp_path / "pass-1", repository, client, terminal_stage=stage).orchestrate_cycle(
            "gfs", _CYCLE, _cohort_basins(stage, order)
        )
    client.status_endpoint_down = False
    assert [(result.stage, result.error_code) for result in first.stages] == [
        (stage, "SLURM_STATUS_QUERY_UNAVAILABLE")
    ]
    row = _row(repository, _job_id(stage))
    assert (row["status"], row["slurm_job_id"]) == ("running", _BOUND_SLURM_ID)
    if len(order) > 1:
        # The reservation recorded the submit-time task order.
        assert [member["model_id"] for member in row["cohort_members"]] == [f"model_{index}" for index in order]
    assert client.task_result_reads == []
    return repository


def _settle_by_restart_reconcile(
    repository: FileOrchestrationJournalRepository,
    client: _Gateway,
    stage: str,
    *,
    master_state: str,
    task_states: list[str],
) -> dict[str, Any]:
    """The pass-start restart reconcile reads Slurm accounting and settles the bound row."""

    row = _row(repository, _job_id(stage))
    gateway_status = {"FAILED": "failed", "CANCELLED": "cancelled"}[master_state]
    # The runtime double's own view agrees: the job ended while nobody polled it.
    client.jobs[_BOUND_SLURM_ID]["status"] = gateway_status

    def _sacct(slurm_job_id: str) -> SacctRecord:
        tasks = tuple(
            SacctRecord(
                f"{slurm_job_id}_{index}",
                state,
                f"nhms_{stage}",
                exit_code="0:0" if state == "COMPLETED" else "1:0",
                comment=row.get("slurm_comment"),
                array_task_id=index,
            )
            for index, state in enumerate(task_states)
        )
        return SacctRecord(
            slurm_job_id,
            master_state,
            f"nhms_{stage}",
            exit_code="1:0",
            comment=row.get("slurm_comment"),
            array_member_job_ids=tuple(task.slurm_job_id for task in tasks),
            array_task_records=tasks,
        )

    outcomes = reconcile_inflight_jobs(repository, sacct_query=_sacct)
    assert [(outcome.job_id, outcome.action, outcome.status) for outcome in outcomes] == [
        (_job_id(stage), "terminal", gateway_status)
    ]
    return _row(repository, _job_id(stage))


def _context(orchestrator: Any, basins: list[dict[str, Any]]) -> CycleOrchestrationContext:
    """The context ``orchestrate_cycle`` builds for these basins."""

    normalized = orchestrator._normalize_cycle_basins(basins, "gfs", _CYCLE_TIME)
    return CycleOrchestrationContext(
        source_id="gfs",
        cycle_time=_CYCLE_TIME,
        cycle_id=_CYCLE_ID,
        run_id=_cycle_orchestration_run_id("gfs", _CYCLE_TIME, normalized),
        all_basins=normalized,
        active_basins=list(normalized),
        restart_stage=_restart_stage_from_basins(normalized),
    )


def _stage_loop(
    tmp_path: Path,
    repository: FileOrchestrationJournalRepository,
    client: _Gateway,
    stage: str,
    order: tuple[int, ...] = (0, 1, 2),
    *,
    retry_service: Any | None = None,
) -> Any:
    """A pass whose stage loop resumes the still-bound row (admission is behind it)."""

    orchestrator = _orchestrator(tmp_path, repository, client, terminal_stage=stage, retry_service=retry_service)
    return orchestrator._run_cycle_chain(_context(orchestrator, _cohort_basins(stage, order)))


def _orchestrate(
    tmp_path: Path,
    repository: FileOrchestrationJournalRepository,
    client: _Gateway,
    stage: str,
    order: tuple[int, ...] = (0, 1, 2),
    *,
    retry_service: Any | None = None,
) -> Any:
    orchestrator = _orchestrator(tmp_path, repository, client, terminal_stage=stage, retry_service=retry_service)
    return orchestrator.orchestrate_cycle("gfs", _CYCLE, _cohort_basins(stage, order))


def _resume(
    tmp_path: Path,
    repository: FileOrchestrationJournalRepository,
    client: _Gateway,
    stage: str,
    order: tuple[int, ...] = (0, 1, 2),
    *,
    job_timeout_seconds: float = 120.0,
) -> tuple[Any, Any]:
    orchestrator = _orchestrator(
        tmp_path, repository, client, terminal_stage=stage, job_timeout_seconds=job_timeout_seconds
    )
    stage_definition = next(definition for definition in orchestrator.stages if definition.stage == stage)
    context = _context(orchestrator, _cohort_basins(stage, order))
    return orchestrator._resume_cycle_stage(stage_definition, context, _row(repository, _job_id(stage)))


def _retry_service(repository: FileOrchestrationJournalRepository, max_retries: int = 1) -> FileJournalRetryService:
    return FileJournalRetryService(repository, RetryConfig(max_retries=max_retries, backoff_schedule=[0]))


def _legacy_log_uri(stage: str) -> str:
    # ``_orchestrator`` configures no published artifact root, so the resume branch
    # advertises the legacy per-stage log under the run.
    return f"s3://nhms/runs/{_RUN_ID}/logs/{stage}.log"


# --- 2.1 failed master, mixed task results -----------------------------------------


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_resumed_failed_master_with_mixed_tasks_is_partially_failed_and_retries_only_the_failed_basin(
    tmp_path: Path, stage: str
) -> None:
    client = _failing_once(stage, ["succeeded", "failed", "succeeded"])
    repository = _seed_bound_running_row(tmp_path, stage, client)

    result = _stage_loop(tmp_path / "pass-2", repository, client, stage, retry_service=_retry_service(repository))

    assert client.jobs[_BOUND_SLURM_ID]["error_code"] == _MASTER_CODE
    master = _row(repository, _job_id(stage))
    # The aggregation's code, not the master's.
    assert (master["status"], master["error_code"]) == ("partially_failed", _FALLBACK_CODE)
    aggregated = [
        event
        for event in _events(repository, _job_id(stage))
        if event.get("event_type") == "status_change" and event.get("status_to") == "partially_failed"
    ]
    assert len(aggregated) == 1
    per_task = {task["model_id"]: task["status"] for task in aggregated[0]["details"]["task_results"]}
    assert per_task == {"model_0": "succeeded", "model_1": "failed", "model_2": "succeeded"}
    # The retry granted resubmits exactly the basin that did not succeed.
    assert [_task_models(submission) for submission in client.submissions] == [
        ["model_0", "model_1", "model_2"],
        ["model_1"],
    ]
    assert _row(repository, f"{_job_id(stage)}_retry_1")["status"] == "succeeded"
    assert result.stages[-1].status == "succeeded"


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_resumed_failed_master_result_carries_what_the_pass_recorded(tmp_path: Path, stage: str) -> None:
    client = _failing(stage, array_results_by_stage={stage: ["succeeded", "failed", "succeeded"]})
    repository = _seed_bound_running_row(tmp_path, stage, client)

    result, aggregation = _resume(tmp_path / "pass-2", repository, client, stage)

    row = _row(repository, _job_id(stage))
    assert aggregation is not None and aggregation.status == "partially_failed"
    assert (row["status"], row["error_code"], row["exit_code"]) == ("partially_failed", _FALLBACK_CODE, 1)
    assert row["finished_at"] == _GATEWAY_FINISHED_AT
    assert (result.status, result.error_code, result.error_message, result.exit_code) == (
        row["status"],
        row["error_code"],
        row["error_message"],
        row["exit_code"],
    )
    assert result.finished_at == datetime(2026, 5, 1, 0, 2, tzinfo=UTC)
    assert [(task["model_id"], task["status"]) for task in result.task_results] == [
        ("model_0", "succeeded"),
        ("model_1", "failed"),
        ("model_2", "succeeded"),
    ]


def test_resumed_failed_master_takes_a_task_level_error_code_when_a_task_carries_one(tmp_path: Path) -> None:
    """Only here do the tasks carry a code (the gateway's never do): the task's code wins."""

    stage = "parse"
    client = _failing(
        stage,
        array_results_by_stage={stage: ["succeeded", "failed", "succeeded"]},
        task_error_code_by_stage={stage: "OUT_OF_MEMORY"},
    )
    repository = _seed_bound_running_row(tmp_path, stage, client)

    _resume(tmp_path / "pass-2", repository, client, stage)

    row = _row(repository, _job_id(stage))
    assert (row["status"], row["error_code"]) == ("partially_failed", "OUT_OF_MEMORY")


# --- 2.2 task results follow the order the row recorded ---------------------------


def test_resumed_parse_maps_tasks_in_the_recorded_order(tmp_path: Path) -> None:
    stage = "parse"
    client = _failing_once(stage, ["failed", "succeeded", "succeeded"])
    repository = _seed_bound_running_row(tmp_path, stage, client, order=(0, 1, 2))

    # The resuming pass lists the same basins in another order.
    retry_service = _retry_service(repository)
    _stage_loop(tmp_path / "pass-2", repository, client, stage, order=(2, 1, 0), retry_service=retry_service)

    assert _row(repository, _job_id(stage))["status"] == "partially_failed"
    # Task 0 was model_0 when the job was submitted; the resuming pass's first basin is model_2.
    assert [_task_models(submission) for submission in client.submissions][1:] == [["model_0"]]


def test_restart_reconciled_failed_forcing_row_maps_tasks_in_the_recorded_order(tmp_path: Path) -> None:
    stage = "forcing"
    client = _failing_once(stage, ["failed", "succeeded", "succeeded"])
    repository = _seed_bound_running_row(tmp_path, stage, client, order=(0, 1, 2))
    _settle_by_restart_reconcile(
        repository, client, stage, master_state="FAILED", task_states=["FAILED", "COMPLETED", "COMPLETED"]
    )

    retry_service = _retry_service(repository)
    _orchestrate(tmp_path / "pass-2", repository, client, stage, order=(2, 1, 0), retry_service=retry_service)

    assert _row(repository, _job_id(stage))["status"] == "partially_failed"
    assert [_task_models(submission) for submission in client.submissions][1:] == [["model_0"]]


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_row_already_partially_failed_maps_tasks_in_the_recorded_order(tmp_path: Path, stage: str) -> None:
    client = _failing_once(stage, ["failed", "succeeded", "succeeded"])
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    # Pass 1: a fresh submission without a retry service leaves the row partially failed.
    first = _orchestrate(tmp_path / "pass-1", repository, client, stage, order=(0, 1, 2))
    assert [(result.stage, result.status) for result in first.stages] == [(stage, "partially_failed")]
    assert _row(repository, _job_id(stage))["status"] == "partially_failed"

    # Pass 2 lists the same basins in another order.
    second = _orchestrate(
        tmp_path / "pass-2", repository, client, stage, order=(2, 1, 0), retry_service=_retry_service(repository)
    )

    # Task 0 was model_0 when the job was submitted; the resuming pass's first basin is model_2.
    assert [_task_models(submission) for submission in client.submissions] == [
        ["model_0", "model_1", "model_2"],
        ["model_0"],
    ]
    assert second.stages[-1].status == "succeeded"


# --- 2.3 a downstream row whose recorded members are not the current basins -------


@pytest.mark.parametrize("stage", _DOWNSTREAM_ARRAY_STAGES)
@pytest.mark.parametrize(
    ("seed_order", "resume_order"),
    [
        pytest.param((0, 1, 2), (0, 1), id="members-differ"),
        # A one-basin cohort's row carries the model id and records no members.
        pytest.param((0,), (0,), id="no-members"),
    ],
)
def test_resumed_failed_master_without_matching_members_records_the_master_outcome_unaggregated(
    tmp_path: Path, stage: str, seed_order: tuple[int, ...], resume_order: tuple[int, ...]
) -> None:
    client = _failing(stage, array_results_by_stage={stage: ["succeeded"] * len(seed_order)})
    repository = _seed_bound_running_row(tmp_path, stage, client, order=seed_order)
    assert bool(_row(repository, _job_id(stage)).get("cohort_members")) is (len(seed_order) > 1)

    result, aggregation = _resume(tmp_path / "pass-2", repository, client, stage, order=resume_order)

    assert aggregation is None
    assert client.task_result_reads == []
    row = _row(repository, _job_id(stage))
    assert (row["status"], row["error_code"], row["exit_code"], row["finished_at"]) == (
        "failed",
        _MASTER_CODE,
        1,
        _GATEWAY_FINISHED_AT,
    )
    assert _status_changes(repository, _job_id(stage))[-1] == ("running", "failed")
    assert (result.status, result.error_code, result.exit_code, result.task_results) == (
        "failed",
        _MASTER_CODE,
        1,
        (),
    )
    assert result.finished_at == datetime(2026, 5, 1, 0, 2, tzinfo=UTC)


# --- 2.4 no task succeeded, the aggregation's code is transient --------------------


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_resumed_failed_master_with_no_task_succeeded_is_retried_on_the_aggregation_code(
    tmp_path: Path, stage: str
) -> None:
    client = _failing_once(stage, ["failed", "failed", "failed"])
    repository = _seed_bound_running_row(tmp_path, stage, client)

    result = _stage_loop(tmp_path / "pass-2", repository, client, stage, retry_service=_retry_service(repository))

    master = _row(repository, _job_id(stage))
    # The aggregation's fallback, not the master's non-transient SLURM_JOB_FAILED.
    assert (master["status"], master["error_code"]) == ("failed", _FALLBACK_CODE)
    # The retry decision scheduled a whole-stage retry instead of a permanent failure.
    assert [_task_models(submission) for submission in client.submissions][1:] == [["model_0", "model_1", "model_2"]]
    assert _row(repository, f"{_job_id(stage)}_retry_1")["status"] == "succeeded"
    assert result.stages[-1].status == "succeeded"


# --- 2.5 per-task accounting unavailable -------------------------------------------


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_resumed_failed_master_without_task_accounting_keeps_the_master_code_and_records_the_gap(
    tmp_path: Path, stage: str
) -> None:
    client = _failing(stage, task_accounting_unavailable_stages={stage})
    repository = _seed_bound_running_row(tmp_path, stage, client)

    result, _aggregation = _resume(tmp_path / "pass-2", repository, client, stage)

    assert client.task_result_reads == [_BOUND_SLURM_ID]
    row = _row(repository, _job_id(stage))
    assert (row["status"], row["error_code"], row["exit_code"]) == ("failed", _MASTER_CODE, 1)
    assert (result.status, result.error_code) == ("failed", _MASTER_CODE)
    gaps = [event for event in _events(repository, _job_id(stage)) if event.get("event_type") == "slurm_accounting_gap"]
    assert gaps


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_resumed_failed_master_without_task_accounting_and_a_non_transient_code_is_permanently_failed(
    tmp_path: Path, stage: str
) -> None:
    client = _Gateway(
        fail_stage=stage,
        error_code_by_stage={stage: "OUT_OF_MEMORY"},
        task_accounting_unavailable_stages={stage},
    )
    repository = _seed_bound_running_row(tmp_path, stage, client)

    _stage_loop(tmp_path / "pass-2", repository, client, stage, retry_service=_retry_service(repository, 3))

    row = _row(repository, _job_id(stage))
    assert (row["status"], row["error_code"]) == ("permanently_failed", "OUT_OF_MEMORY")
    assert len(client.submissions) == 1
    assert _job_ids(repository) == {_job_id(stage)}


# --- 2.6 cancelled master ----------------------------------------------------------


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
@pytest.mark.parametrize(
    "task_states",
    [
        pytest.param(["succeeded", "cancelled", "succeeded"], id="with-succeeded-tasks"),
        pytest.param(["cancelled", "cancelled", "cancelled"], id="all-cancelled"),
    ],
)
def test_resumed_cancelled_master_stays_cancelled_without_aggregation_or_retry(
    tmp_path: Path, stage: str, task_states: list[str]
) -> None:
    client = _Gateway(cancelled_stages={stage}, array_results_by_stage={stage: task_states})
    repository = _seed_bound_running_row(tmp_path, stage, client)
    retry_service = _retry_service(repository, max_retries=3)

    result = _stage_loop(tmp_path / "pass-2", repository, client, stage, retry_service=retry_service)

    row = _row(repository, _job_id(stage))
    assert (row["status"], row["exit_code"], row["finished_at"], row["error_code"]) == (
        "cancelled",
        0,
        _GATEWAY_FINISHED_AT,
        None,
    )
    assert _durable_log_uri(repository, _job_id(stage)) == _legacy_log_uri(stage)
    assert ("fetch_logs", _BOUND_SLURM_ID) in client.calls
    assert _status_changes(repository, _job_id(stage))[-1] == ("running", "cancelled")
    assert client.task_result_reads == []
    assert [(stage_result.stage, stage_result.status) for stage_result in result.stages] == [(stage, "cancelled")]
    assert result.status == "failed"
    assert len(client.submissions) == 1
    assert _job_ids(repository) == {_job_id(stage)}

    # The next pass neither polls nor rewrites the row, and retries nothing.
    settled = _row(repository, _job_id(stage))
    events_before = _events(repository, _job_id(stage))
    calls_before = list(client.calls)
    following = _orchestrate(tmp_path / "pass-3", repository, client, stage, retry_service=retry_service)

    assert [(stage_result.stage, stage_result.status) for stage_result in following.stages] == [(stage, "cancelled")]
    assert client.calls == calls_before
    assert _row(repository, _job_id(stage)) == settled
    assert _events(repository, _job_id(stage)) == events_before
    assert len(client.submissions) == 1
    assert _job_ids(repository) == {_job_id(stage)}


# --- 2.7 a row restart reconcile settled as failed that was a partial failure ------


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_restart_reconciled_failed_row_with_mixed_tasks_becomes_partially_failed(tmp_path: Path, stage: str) -> None:
    client = _Gateway(array_results_by_stage={stage: ["succeeded", "failed", "succeeded"]})
    repository = _seed_bound_running_row(tmp_path, stage, client)
    settled = _settle_by_restart_reconcile(
        repository, client, stage, master_state="FAILED", task_states=["COMPLETED", "FAILED", "COMPLETED"]
    )
    # Restart reconcile records the Slurm state's code and no finish time.
    assert (settled["status"], settled["error_code"], settled["finished_at"]) == ("failed", _MASTER_CODE, None)

    result = _orchestrate(tmp_path / "pass-2", repository, client, stage)

    row = _row(repository, _job_id(stage))
    assert (row["status"], row["error_code"]) == ("partially_failed", _FALLBACK_CODE)
    assert row["finished_at"] is not None
    assert _status_changes(repository, _job_id(stage))[-1] == ("failed", "partially_failed")
    assert [(stage_result.stage, stage_result.status) for stage_result in result.stages] == [
        (stage, "partially_failed")
    ]


# --- 2.8 forcing through the production entry: the immediate submit reconcile -------


@pytest.mark.parametrize(
    ("master", "expected_status"),
    [pytest.param("failed", "partially_failed", id="failed"), pytest.param("cancelled", "cancelled", id="cancelled")],
)
def test_forcing_bound_by_the_immediate_submit_reconcile_is_settled_in_the_same_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, master: str, expected_status: str
) -> None:
    stage = "forcing"
    client = _failing_once(
        stage,
        ["succeeded", "cancelled" if master == "cancelled" else "failed", "succeeded"],
        cancelled_stages={stage} if master == "cancelled" else set(),
        lose_first_submission_of=stage,
    )
    # The Slurm controller and accounting the immediate reconcile reads: job comments are
    # stored, jobs are globally visible, and accounting holds the lost submission under
    # its exact attempt comment.
    monkeypatch.setattr(
        "services.orchestrator.reconcile_sacct_probe._bounded_visibility_stdout",
        lambda _command: "AccountingStoreFlags = job_comment\nPrivateData = none\n",
    )
    monkeypatch.setattr(
        "services.orchestrator.reconcile_comment_sacct._bounded_sacct_stdout",
        lambda _command: "".join(
            f"{_BOUND_SLURM_ID}_{index}|nhms_forcing|RUNNING|0:0|"
            f"{client.submissions[0]['manifest']['comment']}|scheduler|account\n"
            for index in range(3)
        ),
    )
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    orchestrator = _orchestrator(
        tmp_path, repository, client, terminal_stage=stage, retry_service=_retry_service(repository)
    )
    orchestrator.config = replace(
        orchestrator.config, reconcile_slurm_user="scheduler", reconcile_slurm_account="account"
    )

    result = orchestrator.orchestrate_cycle("gfs", _CYCLE, _cohort_basins(stage, (0, 1, 2)))

    row = _row(repository, _job_id(stage))
    assert (row["slurm_job_id"], row["submit_outcome"], row["reconciliation_decision"]) == (
        _BOUND_SLURM_ID,
        "accepted",
        "matched_bound",
    )
    assert row["status"] == expected_status
    if master == "failed":
        assert row["error_code"] == _FALLBACK_CODE
        # The bound master, then the retry of its failed basin.
        assert client.task_result_reads == [_BOUND_SLURM_ID, "2002"]
        # The retry granted resubmits exactly the basin that did not succeed.
        assert [_task_models(submission) for submission in client.submissions][1:] == [["model_1"]]
        assert result.stages[-1].status == "succeeded"
    else:
        assert client.task_result_reads == []
        assert len(client.submissions) == 1
        assert _job_ids(repository) == {_job_id(stage)}
        assert [(stage_result.stage, stage_result.status) for stage_result in result.stages] == [
            (stage, "cancelled")
        ]


# --- 2.9 control: nothing carrying the poll-timeout code is aggregated -------------


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_resumed_poll_timeout_is_not_aggregated_and_its_result_carries_the_timeout(
    tmp_path: Path, stage: str
) -> None:
    client = _Gateway(never_terminal_stage=stage, array_results_by_stage={stage: ["succeeded", "failed", "succeeded"]})
    repository = _seed_bound_running_row(tmp_path, stage, client)

    result, aggregation = _resume(tmp_path / "pass-2", repository, client, stage, job_timeout_seconds=0.2)

    assert aggregation is None
    assert client.task_result_reads == []
    row = _row(repository, _job_id(stage))
    assert (row["status"], row["error_code"]) == ("failed", "SLURM_JOB_TIMEOUT")
    # The stage result carries what the timeout handling recorded.
    assert (result.status, result.error_code, result.error_message) == (
        row["status"],
        row["error_code"],
        row["error_message"],
    )


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_failed_row_an_earlier_timeout_wrote_is_not_aggregated(tmp_path: Path, stage: str) -> None:
    client = _Gateway(never_terminal_stage=stage, array_results_by_stage={stage: ["succeeded", "failed", "succeeded"]})
    repository = _seed_bound_running_row(tmp_path, stage, client)
    _resume(tmp_path / "pass-2", repository, client, stage, job_timeout_seconds=0.2)
    timed_out = _row(repository, _job_id(stage))
    assert (timed_out["status"], timed_out["error_code"]) == ("failed", "SLURM_JOB_TIMEOUT")
    events_before = _events(repository, _job_id(stage))

    # The Slurm job may still be running; the next pass resumes the timed-out row.
    result = _orchestrate(tmp_path / "pass-3", repository, client, stage)

    assert client.task_result_reads == []
    assert _row(repository, _job_id(stage)) == timed_out
    assert _events(repository, _job_id(stage)) == events_before
    assert [(stage_result.stage, stage_result.status) for stage_result in result.stages] == [(stage, "failed")]


# --- 2.10 control: a reconciled failed row whose tasks all failed is left as written


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_restart_reconciled_failed_row_with_all_tasks_failed_is_left_as_written(tmp_path: Path, stage: str) -> None:
    client = _Gateway(array_results_by_stage={stage: ["failed", "failed", "failed"]})
    repository = _seed_bound_running_row(tmp_path, stage, client)
    settled = _settle_by_restart_reconcile(
        repository, client, stage, master_state="FAILED", task_states=["FAILED", "FAILED", "FAILED"]
    )
    events_before = _events(repository, _job_id(stage))

    result = _orchestrate(tmp_path / "pass-2", repository, client, stage)

    assert _row(repository, _job_id(stage)) == settled
    assert (settled["status"], settled["error_code"]) == ("failed", _MASTER_CODE)
    events_after = _events(repository, _job_id(stage))
    status_events = [event for event in events_after if event.get("event_type") == "status_change"]
    assert status_events == [event for event in events_before if event.get("event_type") == "status_change"]
    assert [(stage_result.stage, stage_result.status, stage_result.error_code) for stage_result in result.stages] == [
        (stage, "failed", _MASTER_CODE)
    ]


# --- 2.11 control: a failed row whose recorded members are not the current basins --


@pytest.mark.parametrize("stage", _DOWNSTREAM_ARRAY_STAGES)
@pytest.mark.parametrize(
    ("seed_order", "resume_order"),
    [
        pytest.param((0, 1, 2), (0, 1), id="members-differ"),
        pytest.param((0,), (0,), id="no-members"),
    ],
)
def test_failed_row_without_matching_members_is_left_as_its_writer_recorded_it(
    tmp_path: Path, stage: str, seed_order: tuple[int, ...], resume_order: tuple[int, ...]
) -> None:
    sacct_states = ["COMPLETED", "FAILED", "COMPLETED"] if len(seed_order) > 1 else ["FAILED"]
    gateway_states = {"COMPLETED": "succeeded", "FAILED": "failed"}
    client = _Gateway(array_results_by_stage={stage: [gateway_states[state] for state in sacct_states]})
    repository = _seed_bound_running_row(tmp_path, stage, client, order=seed_order)
    settled = _settle_by_restart_reconcile(repository, client, stage, master_state="FAILED", task_states=sacct_states)
    events_before = _events(repository, _job_id(stage))

    result = _orchestrate(tmp_path / "pass-2", repository, client, stage, order=resume_order)

    assert client.task_result_reads == []
    row = _row(repository, _job_id(stage))
    fields = ("status", "error_code", "finished_at", "exit_code")
    assert {field: row[field] for field in fields} == {field: settled[field] for field in fields}
    assert row == settled
    assert _status_changes(repository, _job_id(stage)) == [
        (event.get("status_from"), event.get("status_to"))
        for event in events_before
        if event.get("event_type") == "status_change"
    ]
    assert [(stage_result.stage, stage_result.status) for stage_result in result.stages] == [(stage, "failed")]


# --- 2.12 control: a row already cancelled is left alone ---------------------------


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_already_cancelled_row_is_not_polled_aggregated_or_rewritten(tmp_path: Path, stage: str) -> None:
    client = _Gateway(array_results_by_stage={stage: ["succeeded", "cancelled", "succeeded"]})
    repository = _seed_bound_running_row(tmp_path, stage, client)
    settled = _settle_by_restart_reconcile(
        repository, client, stage, master_state="CANCELLED", task_states=["COMPLETED", "CANCELLED", "COMPLETED"]
    )
    events_before = _events(repository, _job_id(stage))
    polls_before = dict(client.poll_counts)

    result = _orchestrate(tmp_path / "pass-2", repository, client, stage, retry_service=_retry_service(repository))

    assert client.poll_counts == polls_before
    assert client.task_result_reads == []
    assert _row(repository, _job_id(stage)) == settled
    assert _events(repository, _job_id(stage)) == events_before
    assert [(stage_result.stage, stage_result.status) for stage_result in result.stages] == [(stage, "cancelled")]
    assert len(client.submissions) == 1


# --- 2.13 control: a running forcing row whose member identity does not match -----


def test_running_forcing_row_with_mismatched_member_identity_is_not_polled_or_written(tmp_path: Path) -> None:
    stage = "forcing"
    client = _failing(stage, array_results_by_stage={stage: ["succeeded", "failed", "succeeded"]})
    repository = _seed_bound_running_row(tmp_path, stage, client, order=(0, 1, 2))
    bound = _row(repository, _job_id(stage))
    events_before = _events(repository, _job_id(stage))
    calls_before = list(client.calls)

    # The resuming cohort overlaps the row's members without equalling them: the stage
    # loop selects the row as the unresolved forcing that blocks the cohort.
    result = _stage_loop(tmp_path / "pass-2", repository, client, stage, order=(0, 1))

    assert [(stage_result.stage, stage_result.status, stage_result.error_code) for stage_result in result.stages] == [
        (stage, "reconcile_unverified", "FORCING_RESUME_IDENTITY_MISMATCH")
    ]
    assert client.calls == calls_before
    assert _row(repository, _job_id(stage)) == bound
    assert _events(repository, _job_id(stage)) == events_before
    assert len(client.submissions) == 1


# --- 2.14 control: a resumed master that succeeded; the forecast cohort stage ------


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_resumed_array_whose_master_succeeded_is_aggregated_as_before(tmp_path: Path, stage: str) -> None:
    client = _Gateway(array_results_by_stage={stage: ["succeeded", "succeeded", "succeeded"]})
    repository = _seed_bound_running_row(tmp_path, stage, client)

    result, aggregation = _resume(tmp_path / "pass-2", repository, client, stage)

    assert client.task_result_reads == [_BOUND_SLURM_ID]
    assert aggregation is not None and aggregation.status == "succeeded"
    row = _row(repository, _job_id(stage))
    assert (row["status"], row["error_code"], row["finished_at"]) == ("succeeded", None, _GATEWAY_FINISHED_AT)
    assert _status_changes(repository, _job_id(stage))[-1] == ("running", "succeeded")
    assert result.status == "succeeded"


@pytest.mark.parametrize("master", ["cancelled", "failed"])
def test_forecast_cohort_resume_of_a_polled_failed_or_cancelled_master_keeps_the_accepted_submit_projection(
    tmp_path: Path, master: str
) -> None:
    stage = "forecast"
    client = _Gateway(
        fail_stage=stage,
        cancelled_stages={stage} if master == "cancelled" else set(),
        array_results_by_stage={stage: ["succeeded", master, "succeeded"]},
    )
    repository = _seed_bound_running_row(tmp_path, stage, client)

    result, aggregation = _resume(tmp_path / "pass-2", repository, client, stage)

    # The projection aggregates every task; nothing in this change writes the master.
    assert client.task_result_reads == [_BOUND_SLURM_ID]
    assert aggregation is not None
    assert aggregation.status == "partially_failed"
    row = _row(repository, _job_id(stage))
    # A cancelled forecast master is projected like a failed one: the owner's ruling
    # for the other array stages does not reach the cohort stage.
    assert (row["status"], result.status) == ("partially_failed", "partially_failed")


# --- control: a row restart reconcile could not verify is not settled here --------


@pytest.mark.parametrize("stage", _ARRAY_STAGES)
def test_reconcile_unverified_row_is_not_aggregated_or_rewritten(tmp_path: Path, stage: str) -> None:
    client = _failing(stage, array_results_by_stage={stage: ["succeeded", "failed", "succeeded"]})
    repository = _seed_bound_running_row(tmp_path, stage, client)

    def _foreign_sacct(slurm_job_id: str) -> SacctRecord:
        # Accounting that names another job: the reconcile cannot prove the row's identity.
        return SacctRecord(slurm_job_id, "FAILED", "nhms_foreign", exit_code="1:0", comment="foreign")

    outcomes = reconcile_inflight_jobs(repository, sacct_query=_foreign_sacct)
    assert [(outcome.job_id, outcome.action) for outcome in outcomes] == [(_job_id(stage), "unverified")]
    unverified = _row(repository, _job_id(stage))
    assert unverified["status"] == "reconcile_unverified"
    events_before = _events(repository, _job_id(stage))

    _result, aggregation = _resume(tmp_path / "pass-2", repository, client, stage)

    assert aggregation is None
    assert client.task_result_reads == []
    assert _row(repository, _job_id(stage)) == unverified
    assert _events(repository, _job_id(stage)) == events_before
