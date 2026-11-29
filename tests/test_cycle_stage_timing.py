"""The Slurm wait and the candidate records of a scheduler pass's cycle-stage path (#3498).

A scheduler pass submits every stage through ``orchestrate_cycle`` ->
``chain_stage_execution.submit_and_wait_cycle_stage`` / ``submit_array_stage`` /
``resume_cycle_stage``.  The requirement (``scheduler-pass-timing-instrumentation``):
the gateway submit call and the terminal poll of those functions are Slurm wait on
the stage record, everything else of the stage stays python time, and at level
``candidate`` every basin that entered a stage gets one record carrying an equal
share of the four cohort sub-phases.

Seams: the real ``orchestrate_cycle`` stage loop under a real ``SchedulerPassTiming``
bound the way ``scheduler_execution.execute_candidate_cohort`` binds it.  Only the
Slurm runtime is a double; it sleeps a known time in every submit and status call
and measures that time itself, which is the independent value the records are
checked against.  Delays are tens of milliseconds and every bound is a ratio, so a
loaded runner can only make a call slower, never break an assertion.
"""

from __future__ import annotations

import dataclasses
import io
import json
import time
from collections import defaultdict
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from packages.common.contracts.time_normalization import cycle_id_for
from services.orchestrator.chain import OrchestratorError
from services.orchestrator.file_orchestration_journal import FileOrchestrationJournalRepository
from services.orchestrator.scheduler_execution import SchedulerExecutionContext, execute_candidate_cohort
from services.orchestrator.scheduler_timing import SchedulerPassTiming, set_current_scheduler_pass_timing
from tests.test_chain_stage_poll_isolation import _FORECAST_JOB, _convert_restart_basins, _RuntimeTransitionFault
from tests.test_orchestration_chain import (
    FakeCycleRepository,
    FakeCycleSlurmClient,
    FakeRetryService,
    ImmediateTerminalSlurmClient,
    _basins,
    _orchestrator,
)

_CYCLE = "2026050100"
_CANONICAL = ("convert", "forcing", "forecast", "parse", "state_save_qc")
_SUB_PHASES = ("build_stage_manifest_ms", "submit_sbatch_ms", "poll_until_terminal_ms", "post_stage_hook_ms")
_GATEWAY_DELAY_S = 0.03
_HOOK_DELAY_S = 0.04
_MANIFEST_DELAY_S = 0.03
_FLOAT_EPS_MS = 0.01


class _GatewayDelay:
    """Sleeps in every submit / status call and measures, per stage, the time each took."""

    def __init__(
        self,
        *args: Any,
        delay_s: float = _GATEWAY_DELAY_S,
        fail_submit_stage: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.delay_s = delay_s
        self.fail_submit_stage = fail_submit_stage
        self.submit_ms: dict[str, float] = defaultdict(float)
        self.status_ms: dict[str, float] = defaultdict(float)
        self.calls: list[tuple[str, str]] = []

    def _timed(self, bucket: dict[str, float], method: str, stage: str, call: Any) -> Any:
        self.calls.append((method, stage))
        started = time.monotonic_ns()
        try:
            time.sleep(self.delay_s)
            if method != "get_job_status" and stage == self.fail_submit_stage:
                raise RuntimeError(f"{stage} gateway submit failed")
            return call()
        finally:
            bucket[stage] += (time.monotonic_ns() - started) / 1_000_000.0

    def submit_job(self, payload: dict[str, Any]) -> dict[str, Any]:
        stage = payload["manifest"]["stage"]
        return self._timed(self.submit_ms, "submit_job", stage, lambda: super(_GatewayDelay, self).submit_job(payload))

    def submit_job_array(self, job_type: str, **kwargs: Any) -> dict[str, Any]:
        stage = kwargs["stage_name"]
        return self._timed(
            self.submit_ms,
            "submit_job_array",
            stage,
            lambda: super(_GatewayDelay, self).submit_job_array(job_type, **kwargs),
        )

    def get_job_status(self, job_id: str) -> dict[str, Any]:
        stage = self.jobs[job_id]["stage"]
        return self._timed(
            self.status_ms, "get_job_status", stage, lambda: super(_GatewayDelay, self).get_job_status(job_id)
        )


class _TimedSlurmClient(_GatewayDelay, FakeCycleSlurmClient):
    pass


class _TimedImmediateTerminalClient(_GatewayDelay, ImmediateTerminalSlurmClient):
    pass


def _delay_orchestrator_step(orchestrator: Any, name: str, delay_s: float) -> dict[str, float]:
    """Make ``orchestrator.<name>`` sleep ``delay_s`` first; returns the measured ms per stage."""

    original = getattr(orchestrator, name)
    measured: dict[str, float] = defaultdict(float)

    def _delayed(stage: Any, *args: Any, **kwargs: Any) -> Any:
        started = time.monotonic_ns()
        try:
            time.sleep(delay_s)
            return original(stage, *args, **kwargs)
        finally:
            measured[stage.stage] += (time.monotonic_ns() - started) / 1_000_000.0

    setattr(orchestrator, name, _delayed)
    return measured


def _run(orchestrator: Any, basins: list[dict[str, Any]], *, level: str | None) -> tuple[Any, dict[str, Any] | None]:
    if level is None:
        return orchestrator.orchestrate_cycle("gfs", _CYCLE, basins), None
    timing = SchedulerPassTiming(pass_id=f"scheduler_test_3498{level}", level=level)
    with timing.pass_span(), set_current_scheduler_pass_timing(timing):
        result = orchestrator.orchestrate_cycle("gfs", _CYCLE, basins)
    return result, timing.finalize_evidence(status=result.status)


def _stages(evidence: dict[str, Any]) -> dict[str, dict[str, Any]]:
    records = evidence["stages"]
    by_name = {record["stage_name"]: record for record in records}
    assert len(by_name) == len(records), f"one record per stage expected; got {records!r}"
    return by_name


def _candidates(evidence: dict[str, Any], stage: str) -> list[dict[str, Any]]:
    return [record for record in evidence["candidates"] if record["stage_name"] == stage]


def _gateway_ms(client: _GatewayDelay, stage: str) -> float:
    return client.submit_ms[stage] + client.status_ms[stage]


def _share_sum(records: list[dict[str, Any]], field: str) -> float:
    return sum(record[field] for record in records)


# --- 3.1 ---------------------------------------------------------------------


def test_3_1_stage_records_carry_the_gateway_wait_and_keep_the_hook_in_python_time(tmp_path: Path) -> None:
    client = _TimedSlurmClient()
    orchestrator = _orchestrator(tmp_path, FakeCycleRepository(), client)
    hook_ms = _delay_orchestrator_step(orchestrator, "_after_cycle_stage_terminal", _HOOK_DELAY_S)

    result, evidence = _run(orchestrator, _basins(2), level="stage")

    assert result.status == "complete"
    stages = _stages(evidence)
    assert sorted(stages) == sorted(_CANONICAL)
    for name, record in stages.items():
        gateway = _gateway_ms(client, name)
        assert client.submit_ms[name] > 0 and client.status_ms[name] > 0, name
        assert record["slurm_wait_ms"] >= 0.9 * gateway, (name, record, gateway)
        assert record["python_time_ms"] >= 0.9 * hook_ms[name], (name, record, hook_ms[name])
        assert record["slurm_wait_ms"] <= record["total_wall_ms"] - 0.9 * hook_ms[name], (name, record)
    stage_wait = sum(record["slurm_wait_ms"] for record in stages.values())
    assert evidence["pass"]["slurm_wait_ms"] >= 0.9 * sum(_gateway_ms(client, name) for name in _CANONICAL)
    # Serial stages: the union of the recorded intervals is their sum.
    assert abs(evidence["pass"]["slurm_wait_ms"] - stage_wait) <= 5.0
    assert not evidence.get("invariant_violations")


# --- 3.2 ---------------------------------------------------------------------


def test_3_2_job_terminal_at_submit_puts_the_wait_on_the_submit_span(tmp_path: Path) -> None:
    client = _TimedImmediateTerminalClient()
    orchestrator = _orchestrator(tmp_path, FakeCycleRepository(), client)

    result, evidence = _run(orchestrator, _basins(2), level="candidate")

    assert result.status == "complete"
    # The poll made no status call (the double would have raised).
    assert dict(client.status_ms) == {}
    assert set(client.poll_counts.values()) == {0}
    stages = _stages(evidence)
    assert sorted(stages) == sorted(_CANONICAL)
    for name, record in stages.items():
        assert client.submit_ms[name] > 0, name
        assert record["slurm_wait_ms"] >= 0.9 * client.submit_ms[name], (name, record)
        records = _candidates(evidence, name)
        assert len(records) == 2
        assert _share_sum(records, "submit_sbatch_ms") >= 0.9 * client.submit_ms[name]
        assert {record["poll_until_terminal_ms"] for record in records} == {0.0}
    assert not evidence.get("invariant_violations")


# --- 3.3 ---------------------------------------------------------------------


def test_3_3_resumed_stage_records_its_poll(tmp_path: Path) -> None:
    """A bound, non-terminal convert job is resumed and polled to terminal."""

    client = _TimedSlurmClient()
    repository = FakeCycleRepository()
    orchestrator = _orchestrator(tmp_path, repository, client)
    convert = orchestrator.stages[0]
    assert convert.stage == "convert"
    # ``model_id=None`` keeps the row out of the per-basin ``PIPELINE_ALREADY_ACTIVE`` probe.
    repository.jobs["job_cycle_gfs_2026050100_convert"] = {
        "job_id": "job_cycle_gfs_2026050100_convert",
        "run_id": "cycle_gfs_2026050100",
        "cycle_id": "gfs_2026050100",
        "job_type": convert.job_type,
        "model_id": None,
        "stage": "convert",
        "status": "running",
        "slurm_job_id": "2001",
        "idempotency_key": "cycle_gfs_2026050100:convert",
        "submitted_at": "2026-05-01T00:00:00Z",
    }
    client.jobs["2001"] = {
        "job_id": "2001",
        "run_id": "cycle_gfs_2026050100",
        "model_id": None,
        "stage": "convert",
        "status": "running",
        "submitted_at": "2026-05-01T00:00:00Z",
        "started_at": None,
        "finished_at": None,
        "exit_code": None,
        "error_code": None,
        "error_message": None,
        "payload": {"stage": "convert"},
        "stage_attempt": 0,
    }
    client.poll_counts["2001"] = 0
    client.next_job = 2001

    result, evidence = _run(orchestrator, _basins(2), level="candidate")

    assert result.status == "complete"
    # Resumed, not resubmitted.
    assert ("submit_job", "convert") not in client.calls
    assert client.status_ms["convert"] > 0
    convert_record = _stages(evidence)["convert"]
    assert convert_record["slurm_wait_ms"] >= 0.9 * client.status_ms["convert"], convert_record
    records = _candidates(evidence, "convert")
    assert len(records) == 2
    assert _share_sum(records, "poll_until_terminal_ms") >= 0.9 * client.status_ms["convert"]
    assert {record["submit_sbatch_ms"] for record in records} == {0.0}
    assert not evidence.get("invariant_violations")


# --- 3.4a --------------------------------------------------------------------


def _stage_outcomes(result: Any) -> list[tuple[Any, ...]]:
    return [(stage.stage, stage.status, stage.error_code, stage.error_message) for stage in result.stages]


@pytest.mark.parametrize("failing_stage", ["convert", "forecast"])
def test_3_4a_submit_that_raises_keeps_the_stage_result_and_attributes_its_wall(
    tmp_path: Path, failing_stage: str
) -> None:
    outcomes: dict[str, Any] = {}
    for level in (None, "stage"):
        client = _TimedSlurmClient(fail_submit_stage=failing_stage)
        orchestrator = _orchestrator(tmp_path / str(level), FakeCycleRepository(), client)
        result, evidence = _run(orchestrator, _basins(2), level=level)
        outcomes[str(level)] = (result.status, _stage_outcomes(result))
    assert outcomes["stage"] == outcomes["None"]
    status, stage_outcomes = outcomes["stage"]
    assert status == "failed"
    assert stage_outcomes[-1][:2] == (failing_stage, "submission_failed")
    record = _stages(evidence)[failing_stage]
    assert client.submit_ms[failing_stage] > 0
    assert record["slurm_wait_ms"] >= 0.9 * client.submit_ms[failing_stage], record
    assert not evidence.get("invariant_violations")


# --- 3.4b --------------------------------------------------------------------


@pytest.mark.parametrize(
    "error_code", ["ACCEPTED_SUBMIT_RUNTIME_TRANSITION_CONFLICT", "ACCEPTED_SUBMIT_RUNTIME_TRANSITION_UNAVAILABLE"]
)
def test_3_4b_error_escaping_the_poll_leaves_the_timing_intact(tmp_path: Path, error_code: str) -> None:
    raised: dict[str, str] = {}
    for level in (None, "candidate"):
        journal = FileOrchestrationJournalRepository(tmp_path / str(level) / "journal")
        repository = _RuntimeTransitionFault(journal, job_id=_FORECAST_JOB, error_code=error_code)
        client = _TimedSlurmClient()
        orchestrator = _orchestrator(tmp_path / str(level), repository, client)
        timing = SchedulerPassTiming(pass_id="scheduler_test_3498poll", level="candidate")
        with pytest.raises(OrchestratorError) as caught:
            if level is None:
                orchestrator.orchestrate_cycle("gfs", _CYCLE, _convert_restart_basins())
            else:
                with timing.pass_span(), set_current_scheduler_pass_timing(timing):
                    orchestrator.orchestrate_cycle("gfs", _CYCLE, _convert_restart_basins())
        raised[str(level)] = caught.value.error_code
        assert repository.faults == 1
    assert raised == {"None": error_code, "candidate": error_code}

    evidence = timing.finalize_evidence(status="failed")
    forecast = _stages(evidence)["forecast"]
    assert client.status_ms["forecast"] > 0
    assert forecast["slurm_wait_ms"] >= 0.9 * _gateway_ms(client, "forecast"), forecast
    records = _candidates(evidence, "forecast")
    assert sorted((record["model_id"], record["basin"]) for record in records) == [
        ("model_0", "basin_0"),
        ("model_1", "basin_1"),
    ]
    assert _share_sum(records, "poll_until_terminal_ms") >= 0.9 * client.status_ms["forecast"]
    assert {record["post_stage_hook_ms"] for record in records} == {0.0}


# --- 3.5 ---------------------------------------------------------------------


def _assert_equal_shares(records: list[dict[str, Any]], stage_record: dict[str, Any]) -> None:
    for field in (*_SUB_PHASES, "total_wall_ms"):
        values = {record[field] for record in records}
        assert len(values) == 1, (field, values)
    for record in records:
        assert record["candidate_started_ms_from_pass_entry"] == stage_record["stage_started_ms_from_pass_entry"]
        assert record["candidate_finished_ms_from_pass_entry"] == stage_record["stage_finished_ms_from_pass_entry"]
    assert abs(_share_sum(records, "total_wall_ms") - stage_record["total_wall_ms"]) <= _FLOAT_EPS_MS
    # Every Slurm-wait interval of a stage is a submit or a poll span.
    slurm_shares = _share_sum(records, "submit_sbatch_ms") + _share_sum(records, "poll_until_terminal_ms")
    assert abs(slurm_shares - stage_record["slurm_wait_ms"]) <= _FLOAT_EPS_MS


def test_3_5_candidate_records_share_the_cohort_sub_phases_among_the_entering_basins(tmp_path: Path) -> None:
    # Task 1 of the forcing array fails: three basins enter convert and forcing, two the rest.
    client = _TimedSlurmClient(array_results_by_stage={"forcing": ["succeeded", "failed", "succeeded"]})
    orchestrator = _orchestrator(tmp_path, FakeCycleRepository(), client)
    hook_ms = _delay_orchestrator_step(orchestrator, "_after_cycle_stage_terminal", _HOOK_DELAY_S)
    manifest_ms = _delay_orchestrator_step(orchestrator, "_build_cycle_stage_manifest", _MANIFEST_DELAY_S)

    result, evidence = _run(orchestrator, _basins(3), level="candidate")

    assert [(stage.stage, stage.status) for stage in result.stages][1] == ("forcing", "partially_failed")
    stages = _stages(evidence)
    expected_members = {
        "convert": [0, 1, 2],
        "forcing": [0, 1, 2],
        "forecast": [0, 2],
        "parse": [0, 2],
        "state_save_qc": [0, 2],
    }
    assert {record["stage_name"] for record in evidence["candidates"]} == set(_CANONICAL)
    for name, members in expected_members.items():
        records = _candidates(evidence, name)
        assert sorted((record["model_id"], record["basin"], record["source_id"]) for record in records) == [
            (f"model_{index}", f"basin_{index}", "gfs") for index in members
        ]
        for record in records:
            assert set(_SUB_PHASES) <= set(record), record
            assert record["schema_version"] == evidence["schema_version"]
        _assert_equal_shares(records, stages[name])
        assert _share_sum(records, "submit_sbatch_ms") >= 0.9 * client.submit_ms[name]
        assert _share_sum(records, "poll_until_terminal_ms") >= 0.9 * client.status_ms[name]
        assert _share_sum(records, "post_stage_hook_ms") >= 0.9 * hook_ms[name]
        assert _share_sum(records, "build_stage_manifest_ms") >= 0.9 * manifest_ms[name]
    assert not evidence.get("invariant_violations")


def test_3_5_a_sub_phase_that_did_not_run_is_zero(tmp_path: Path) -> None:
    client = _TimedSlurmClient(fail_submit_stage="forecast")
    orchestrator = _orchestrator(tmp_path, FakeCycleRepository(), client)

    result, evidence = _run(orchestrator, _basins(2), level="candidate")

    assert (result.stages[-1].stage, result.stages[-1].status) == ("forecast", "submission_failed")
    records = _candidates(evidence, "forecast")
    assert len(records) == 2
    assert {record["poll_until_terminal_ms"] for record in records} == {0.0}
    assert {record["post_stage_hook_ms"] for record in records} == {0.0}
    assert _share_sum(records, "submit_sbatch_ms") >= 0.9 * client.submit_ms["forecast"] > 0
    _assert_equal_shares(records, _stages(evidence)["forecast"])


def test_3_5_a_stage_no_basin_entered_writes_no_record(tmp_path: Path) -> None:
    client = _TimedSlurmClient(delay_s=0.0)
    orchestrator = _orchestrator(tmp_path, FakeCycleRepository(), client)
    apply_progress = orchestrator._apply_array_progress

    def _no_basin_leaves_forcing(stage: Any, context: Any, aggregation: Any) -> None:
        apply_progress(stage, context, aggregation)
        if stage.stage == "forcing":
            context.active_basins = []

    orchestrator._apply_array_progress = _no_basin_leaves_forcing

    result, evidence = _run(orchestrator, _basins(3), level="candidate")

    assert (result.stages[-1].stage, result.stages[-1].error_code) == ("forecast", "NO_ACTIVE_BASINS")
    assert _stages(evidence)["forecast"]["basin_count"] == 0
    assert _candidates(evidence, "forecast") == []
    assert len(_candidates(evidence, "convert")) == 3
    assert len(_candidates(evidence, "forcing")) == 3
    assert not evidence.get("invariant_violations")


# --- 3.6 ---------------------------------------------------------------------

_PER_BASIN_FIELDS = (
    "output_uri_lookup_ms",
    "basin_manifest_build_ms",
    "slurm_env_check_ms",
    "secret_manifest_scan_ms",
    "resource_profile_check_ms",
)
_PER_COHORT_FIELDS = ("stage_raw_input_ms", "orchestrator_dispatch_ms")


def _unexpected(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError(f"unexpected scheduler context call: {args!r} {kwargs!r}")


def _execution_context(
    orchestrator: Any,
    timing: SchedulerPassTiming,
    basins: list[dict[str, Any]],
    *,
    output_uri_delay_s: dict[str, float] | None = None,
) -> Any:
    """The scheduler-side surface ``execute_candidate_cohort`` reads on a clean, Slurm-enabled cohort.

    ``output_uri_delay_s`` makes a basin's output-uri lookup sleep, so that basin's
    ``output_uri_lookup_ms`` is a known lower bound distinct from the others'.
    """

    by_model = {basin["model_id"]: basin for basin in basins}
    delays = output_uri_delay_s or {}

    def _output_uri(candidate: Any, object_store: Any) -> str:
        time.sleep(delays.get(candidate.model_id, 0.0))
        return f"s3://nhms/runs/{candidate.model_id}/output/"

    provided: dict[str, Any] = {
        "config": SimpleNamespace(slurm_execution_enabled=True, slurm_env={}),
        "forcing_producer": None,
        "orchestrator_for": lambda source_id: orchestrator,
        "candidate_output_uri": _output_uri,
        "candidate_basin_manifest": lambda candidate, **kwargs: dict(by_model[candidate.model_id]),
        "secret_manifest_findings": lambda manifest, label: [],
        "slurm_resource_profile_blockers": lambda profile: [],
        "candidate_execution_evidence": lambda result, candidates, **kwargs: [],
        "unknown_after_attempt": "unknown_after_attempt",
        "timing": timing,
    }
    values = {
        field.name: provided.get(field.name, _unexpected) for field in dataclasses.fields(SchedulerExecutionContext)
    }
    return SchedulerExecutionContext(**values)


class _FanOutSpy(SchedulerPassTiming):
    """The real collector; it also keeps what each fan-out call carried (keyed by its match key)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.fan_out: dict[tuple[Any, ...], dict[str, float]] = {}

    def attribute_per_basin_fields(
        self, *, basin: str, source_id: str, fields: dict[str, float], **kwargs: Any
    ) -> None:
        self.fan_out[(basin, source_id, kwargs.get("cycle_id"))] = dict(fields)
        super().attribute_per_basin_fields(basin=basin, source_id=source_id, fields=fields, **kwargs)


def _run_cohort(
    orchestrator: Any,
    timing: SchedulerPassTiming,
    cycle_time: datetime,
    *,
    output_uri_delay_s: dict[str, float],
) -> str:
    """One ``execute_candidate_cohort`` call for two basins of ``gfs`` at ``cycle_time``; returns its cycle id."""

    cycle_id = cycle_id_for("gfs", cycle_time)
    basins = _basins(2)
    for basin in basins:
        basin["run_id"] = f"{basin['run_id']}_{cycle_time:%H}"
    candidates = [
        SimpleNamespace(
            candidate_id=f"gfs:{cycle_time:%Y%m%d%H}:{basin['model_id']}",
            source_id="gfs",
            cycle_id=cycle_id,
            cycle_time_utc=cycle_time,
            model_id=basin["model_id"],
            basin_id=basin["basin_id"],
            basin_version_id=basin["basin_version_id"],
            river_network_version_id=basin["river_network_version_id"],
            resource_profile={},
            state_evidence={},
            slurm_array_max_concurrent=None,
        )
        for basin in basins
    ]
    execute_candidate_cohort(
        _execution_context(orchestrator, timing, basins, output_uri_delay_s=output_uri_delay_s),
        "gfs",
        cycle_time,
        cycle_id,
        candidates,
        orchestration_run_id=None,
    )
    return cycle_id


_FAN_OUT_FIELDS = (*_PER_BASIN_FIELDS, *_PER_COHORT_FIELDS)
_LOOKUP_DELAY_S = 0.04


def test_3_6_per_basin_fields_reach_the_records_of_every_stage_the_basin_entered(tmp_path: Path) -> None:
    orchestrator = _orchestrator(tmp_path, FakeCycleRepository(), _TimedSlurmClient(delay_s=0.0))
    timing = _FanOutSpy(pass_id="scheduler_test_3498cohort", level="candidate")

    with timing.pass_span():
        _run_cohort(
            orchestrator, timing, datetime(2026, 5, 1, tzinfo=UTC), output_uri_delay_s={"model_1": _LOOKUP_DELAY_S}
        )

    evidence = timing.finalize_evidence(status="submitted")
    measured = {key[0]: fields for key, fields in timing.fan_out.items()}
    assert sorted(measured) == ["basin_0", "basin_1"]
    assert measured["basin_1"]["output_uri_lookup_ms"] >= 0.9 * _LOOKUP_DELAY_S * 1000
    assert measured["basin_0"] != measured["basin_1"]
    for basin in ("basin_0", "basin_1"):
        records = [record for record in evidence["candidates"] if record["basin"] == basin]
        assert sorted(record["stage_name"] for record in records) == sorted(_CANONICAL)
        for record in records:
            assert record["source_id"] == "gfs"
            # This basin's measurements, not the other basin's.
            assert {field: record[field] for field in _FAN_OUT_FIELDS} == measured[basin], (basin, record)
    assert min(
        record["output_uri_lookup_ms"] for record in evidence["candidates"] if record["basin"] == "basin_1"
    ) >= 0.9 * _LOOKUP_DELAY_S * 1000


def test_fan_out_of_two_cycles_of_one_basin_keeps_each_cycles_values(tmp_path: Path) -> None:
    """Two cohorts of the same basin and source in one pass (``max_cycles_per_source > 1``)."""

    orchestrator = _orchestrator(tmp_path, FakeCycleRepository(), _TimedSlurmClient(delay_s=0.0))
    timing = _FanOutSpy(pass_id="scheduler_test_3498twocyc", level="candidate")
    delays = {
        # Each cycle delays the other basin, so an overwrite shows as a value below the bound.
        datetime(2026, 5, 1, 0, tzinfo=UTC): {"model_1": _LOOKUP_DELAY_S},
        datetime(2026, 5, 1, 6, tzinfo=UTC): {"model_0": _LOOKUP_DELAY_S},
    }

    with timing.pass_span():
        cycle_ids = {
            cycle_time: _run_cohort(orchestrator, timing, cycle_time, output_uri_delay_s=delay)
            for cycle_time, delay in delays.items()
        }

    evidence = timing.finalize_evidence(status="submitted")
    assert sorted(cycle_ids.values()) == ["gfs_2026050100", "gfs_2026050106"]
    for cycle_time, cycle_id in cycle_ids.items():
        delayed_basin = "basin_1" if cycle_time.hour == 0 else "basin_0"
        for basin in ("basin_0", "basin_1"):
            measured = timing.fan_out[(basin, "gfs", cycle_id)]
            records = [
                record
                for record in evidence["candidates"]
                if record["basin"] == basin and record.get("cycle_id") == cycle_id
            ]
            assert sorted(record["stage_name"] for record in records) == sorted(_CANONICAL), (cycle_id, basin)
            for record in records:
                assert {field: record[field] for field in _FAN_OUT_FIELDS} == measured, (cycle_id, basin, record)
                if basin == delayed_basin:
                    assert record["output_uri_lookup_ms"] >= 0.9 * _LOOKUP_DELAY_S * 1000, (cycle_id, record)
    # The stage records of the same cycles carry the same cycle id string.
    assert {record["cycle_id"] for record in evidence["stages"]} == set(cycle_ids.values())


# --- 3.7 (guard) -------------------------------------------------------------


@pytest.mark.parametrize("level", ["pass", "stage", "candidate"])
def test_3_7_candidate_records_stay_out_of_stdout_and_below_level_candidate(tmp_path: Path, level: str) -> None:
    orchestrator = _orchestrator(tmp_path, FakeCycleRepository(), FakeCycleSlurmClient())
    buffer = io.StringIO()

    with redirect_stdout(buffer):
        result, evidence = _run(orchestrator, _basins(2), level=level)

    assert result.status == "complete"
    if level != "candidate":
        assert evidence["candidates"] == []
    for line in buffer.getvalue().splitlines():
        record = json.loads(line)
        assert record["phase"].split(":")[0] in {"pass", "stage"}, record
        assert "candidate_started_ms_from_pass_entry" not in record and "model_id" not in record, record


# --- 3.8 (guard) -------------------------------------------------------------


def _normalized(value: Any, root: Path) -> Any:
    return json.loads(json.dumps(value, default=str, sort_keys=True).replace(str(root), "<root>"))


def _without_wall_clock_stamps(value: Any, since: datetime) -> Any:
    """Mask ``*_at`` stamps the run took from the wall clock (row bookkeeping, not the double's times)."""

    if isinstance(value, dict):
        masked: dict[str, Any] = {}
        for key, item in value.items():
            if key.endswith("_at") and isinstance(item, str):
                try:
                    stamp = datetime.fromisoformat(item.replace("Z", "+00:00"))
                except ValueError:
                    stamp = None
                if stamp is not None and stamp.tzinfo is not None and stamp >= since:
                    masked[key] = "<wall-clock>"
                    continue
            masked[key] = _without_wall_clock_stamps(item, since)
        return masked
    if isinstance(value, list):
        return [_without_wall_clock_stamps(item, since) for item in value]
    return value


def _fake_repository_rows(repository: FakeCycleRepository) -> dict[str, Any]:
    return {
        "jobs": repository.jobs,
        "events": repository.events,
        "cycle_statuses": repository.cycle_statuses,
        "hydro_runs": repository.hydro_runs,
    }


def _scenario_happy(root: Path) -> tuple[Any, _GatewayDelay, list[dict[str, Any]], Any]:
    repository = FakeCycleRepository()
    client = _TimedSlurmClient(delay_s=0.0)
    return _orchestrator(root, repository, client), client, _basins(2), lambda: _fake_repository_rows(repository)


def _scenario_partial_with_nested_retry(root: Path) -> tuple[Any, _GatewayDelay, list[dict[str, Any]], Any]:
    repository = FakeCycleRepository()
    client = _TimedSlurmClient(
        delay_s=0.0, array_results_by_stage={"forcing": [["succeeded", "failed", "succeeded"], ["succeeded"]]}
    )
    orchestrator = _orchestrator(root, repository, client, retry_service=FakeRetryService(max_retries=1))
    return orchestrator, client, _basins(3), lambda: _fake_repository_rows(repository)


def _scenario_submit_raises(root: Path) -> tuple[Any, _GatewayDelay, list[dict[str, Any]], Any]:
    repository = FakeCycleRepository()
    client = _TimedSlurmClient(delay_s=0.0, fail_submit_stage="forecast")
    return _orchestrator(root, repository, client), client, _basins(2), lambda: _fake_repository_rows(repository)


def _scenario_error_escapes_poll(root: Path) -> tuple[Any, _GatewayDelay, list[dict[str, Any]], Any]:
    journal = FileOrchestrationJournalRepository(root / "journal")
    repository = _RuntimeTransitionFault(
        journal, job_id=_FORECAST_JOB, error_code="ACCEPTED_SUBMIT_RUNTIME_TRANSITION_UNAVAILABLE"
    )
    client = _TimedSlurmClient(delay_s=0.0)

    def _rows() -> dict[str, Any]:
        reader = FileOrchestrationJournalRepository(journal.root)
        return {"jobs": reader.query_pipeline_jobs_by_cycle(f"gfs_{_CYCLE}")}

    return _orchestrator(root, repository, client), client, _convert_restart_basins(), _rows


@pytest.mark.parametrize(
    "scenario",
    [_scenario_happy, _scenario_partial_with_nested_retry, _scenario_submit_raises, _scenario_error_escapes_poll],
    ids=["happy", "partial_with_nested_retry", "submit_raises", "error_escapes_poll"],
)
def test_3_8_results_gateway_calls_and_journal_rows_do_not_depend_on_the_collector(
    tmp_path: Path, scenario: Any
) -> None:
    observed: dict[str, Any] = {}
    stdout_shape: dict[str, list[tuple[str, str | None]]] = {}
    since = datetime.now(UTC) - timedelta(minutes=1)
    for level in (None, "pass", "stage", "candidate"):
        root = tmp_path / str(level)
        orchestrator, client, basins, rows = scenario(root)
        buffer = io.StringIO()
        outcome: dict[str, Any]
        with redirect_stdout(buffer):
            try:
                result, _evidence = _run(orchestrator, basins, level=level)
            except OrchestratorError as error:
                outcome = {"raised": type(error).__name__, "error_code": error.error_code}
            else:
                outcome = {
                    "status": result.status,
                    "stages": [dataclasses.asdict(stage) for stage in result.stages],
                    "candidate_outcomes": result.candidate_outcomes,
                }
        observed[str(level)] = _without_wall_clock_stamps(
            _normalized({"outcome": outcome, "calls": client.calls, "rows": rows()}, root), since
        )
        stdout_shape[str(level)] = [
            (record["phase"], record.get("stage_name"))
            for record in map(json.loads, buffer.getvalue().splitlines())
        ]
    baseline = observed["None"]
    # Non-vacuous: something ran, reached the gateway and wrote rows.
    assert baseline["outcome"].get("stages") or baseline["outcome"].get("raised")
    assert baseline["calls"]
    assert baseline["rows"]["jobs"]
    if scenario is _scenario_partial_with_nested_retry:
        assert baseline["calls"].count(["submit_job_array", "forcing"]) == 2
    for level in ("pass", "stage", "candidate"):
        assert observed[level] == baseline, level
    assert stdout_shape["None"] == []
    assert stdout_shape["candidate"] == stdout_shape["stage"]


# --- 3.9 (guard) -------------------------------------------------------------


def test_3_9_publish_and_a_retry_inside_a_stage_keep_one_record_per_stage(tmp_path: Path) -> None:
    client = _TimedSlurmClient(
        delay_s=0.0,
        failures_before_success_by_stage={"convert": 1},
        error_code_by_stage={"convert": "SLURM_TIMEOUT"},
    )
    orchestrator = _orchestrator(tmp_path, FakeCycleRepository(), client, retry_service=FakeRetryService(max_retries=1))

    result, evidence = _run(orchestrator, _basins(2), level="candidate")

    assert result.status == "complete"
    assert [method for method, stage in client.calls if stage == "convert" and method.startswith("submit")] == [
        "submit_job",
        "submit_job",
    ]
    assert ("submit_job", "publish") in client.calls
    stages = _stages(evidence)
    assert sorted(stages) == sorted(_CANONICAL)
    assert "publish" not in {record["stage_name"] for record in evidence["candidates"]}
    assert not evidence.get("invariant_violations")


def test_retries_inside_a_stage_accumulate_into_its_one_record(tmp_path: Path) -> None:
    """Design D2: retries inside a stage add up -- in the stage wait and in each sub-phase share."""

    client = _TimedSlurmClient(
        failures_before_success_by_stage={"convert": 1},
        error_code_by_stage={"convert": "SLURM_TIMEOUT"},
    )
    orchestrator = _orchestrator(tmp_path, FakeCycleRepository(), client, retry_service=FakeRetryService(max_retries=1))

    result, evidence = _run(orchestrator, _basins(2), level="candidate")

    assert result.status == "complete"
    assert client.calls.count(("submit_job", "convert")) == 2
    convert = _stages(evidence)["convert"]
    assert convert["slurm_wait_ms"] >= 0.9 * _gateway_ms(client, "convert"), convert
    records = _candidates(evidence, "convert")
    assert len(records) == 2
    assert _share_sum(records, "submit_sbatch_ms") >= 0.9 * client.submit_ms["convert"]
    assert _share_sum(records, "poll_until_terminal_ms") >= 0.9 * client.status_ms["convert"]
    _assert_equal_shares(records, convert)


def test_the_closing_hook_of_a_partial_failure_retry_is_post_stage_hook_time(tmp_path: Path) -> None:
    """Design D2: every ``_after_cycle_stage_terminal`` call of a stage, including the
    one ``_retry_partial_array_stage`` makes after its nested retry, is post-stage-hook time."""

    client = _TimedSlurmClient(
        delay_s=0.0, array_results_by_stage={"forcing": [["succeeded", "failed", "succeeded"], ["succeeded"]]}
    )
    orchestrator = _orchestrator(tmp_path, FakeCycleRepository(), client, retry_service=FakeRetryService(max_retries=1))
    hook = orchestrator._after_cycle_stage_terminal
    forcing_hook_calls: list[float] = []

    def _closing_call_is_slow(stage: Any, *args: Any, **kwargs: Any) -> Any:
        started = time.monotonic_ns()
        try:
            # Calls 1 and 2 close the first and the nested submission; call 3 is the retry's own.
            if stage.stage == "forcing" and len(forcing_hook_calls) == 2:
                time.sleep(_HOOK_DELAY_S)
            return hook(stage, *args, **kwargs)
        finally:
            if stage.stage == "forcing":
                forcing_hook_calls.append((time.monotonic_ns() - started) / 1_000_000.0)

    orchestrator._after_cycle_stage_terminal = _closing_call_is_slow

    result, evidence = _run(orchestrator, _basins(3), level="candidate")

    assert result.status == "complete"
    assert (result.stages[1].stage, result.stages[1].status) == ("forcing", "succeeded")
    assert client.calls.count(("submit_job_array", "forcing")) == 2
    assert len(forcing_hook_calls) == 3
    records = _candidates(evidence, "forcing")
    assert len(records) == 3
    assert _share_sum(records, "post_stage_hook_ms") >= 0.9 * forcing_hook_calls[2]
    assert forcing_hook_calls[2] >= _HOOK_DELAY_S * 1000
    _assert_equal_shares(records, _stages(evidence)["forcing"])
