"""A manual-retry marker restarts a candidate at its failed stage (#2600).

Production incident (the retired node-22 host, 2026-09-23): ``basins_hlj`` IFS 2026092212 failed only its
``state_save_qc``; the operator marked the model-less cohort master
``cycle_ifs_2026092212_convert_dg_...`` (``record_manual_repair``) and the next pass reran
convert -> forcing -> forecast -> state_save_qc (19 minutes for a 9-second stage).

Requirement (``openspec/changes/retry-blocked-reads-failed-stage-restart``,
production-scheduler-orchestration): the marker restarts at a failed ``parse`` /
``state_save_qc`` / ``publish`` when the candidate's own forecast output is provably
durable, at a failed ``forecast`` only with the forcing witness, and otherwise reruns the
full chain; a restart stage it adds that a guard refuses is dropped (full chain), never
turned into a blocker.

Seams: the real ``orchestrate_cycle`` stage loop over a real
``FileOrchestrationJournalRepository`` (``tests/test_cohort_membership_attribution.py``
harness), the real ``candidate_state`` read and ``_candidate_state_decision``, the real
``_candidate_basin_manifest`` (whose top-level ``restart_stage`` is the chain's only
restart source), and the fake Slurm runtime's submitted stage sequence.  The strict
warm-start lane runs the REAL scheduler candidate construction
(``tests/test_production_scheduler._seed_budget_journal``).  Only Slurm is a double.
"""

from __future__ import annotations

import json
import os
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from packages.common.object_store import LocalObjectStore
from services.orchestrator import scheduler as scheduler_module
from services.orchestrator import scheduler_candidate_manifest as manifest_module
from services.orchestrator import scheduler_candidates as scheduler_candidates_module
from services.orchestrator.file_orchestration_journal import FileJournalRetryService, FileOrchestrationJournalRepository
from services.orchestrator.retry import RetryConfig
from services.orchestrator.scheduler_state_failure import (
    _failed_stage,
    _forcing_input_failure,
    _manual_retry_own_forecast_output,
)
from services.orchestrator.scheduler_state_rows import _canonical_downstream_stage
from services.orchestrator.scheduler_state_types import CandidateStateDecision
from tests.test_cohort_membership_attribution import (
    _CYCLE,
    _CYCLE_ID,
    _candidate,
    _cohort_basins,
    _cohort_run_id,
    _decision,
    _members_with_blank_model,
    _run_pass,
    _Runtime,
    _state,
    _state_save_qc_terminal,  # noqa: F401 -- autouse: the production terminal stage
)

_OUTPUT_URI = "s3://nhms/runs/out.nc"
_ADDED = "manual_retry_restart_stage_added"
_DROPPED = "manual_retry_restart_stage_dropped"
_FORCING_INPUT = "manual_retry_forcing_input_failure"
_PRE_FORECAST = "manual_retry_pre_forecast_failure"
_UPGRADED = "strict_warm_start_retry_run_manifest_mismatch"
_RESTART_KEYS = ("restart_stage", "restart_from_stage", "durable_shud_output_reused", _ADDED, _DROPPED)


def _mark(repository: FileOrchestrationJournalRepository, run_id: str) -> None:
    """The operator channel of the incident: ``node22_manual_retry_failed_runs.py --execute``."""

    FileJournalRetryService(repository).record_manual_repair(run_id, trusted_internal=True)


def _decisions(repository: FileOrchestrationJournalRepository, candidates: list[Any]) -> list[Any]:
    return [_decision(repository, candidate) for candidate in candidates]


def _pass_two_basins(candidates: list[Any], decisions: list[Any]) -> tuple[list[dict[str, Any]], list[Any]]:
    """What the scheduler hands the chain for these decisions.

    The restart cohort comes from the scheduler's own restart-stage reader, and every
    member's top-level ``restart_stage`` / attempt fields come from the REAL manifest
    builder -- never hand-written -- so a later rewrite of the decision would show here.
    """

    evidenced = [
        replace(candidate, state_evidence=dict(decision.evidence))
        for candidate, decision in zip(candidates, decisions, strict=True)
    ]
    stages = {scheduler_module._candidate_restart_stage(candidate) for candidate in evidenced}
    assert len(stages) == 1, f"the members must form ONE restart cohort: {stages}"
    (stage,) = stages
    run_id = _cohort_run_id(stage, evidenced)
    manifests = [
        manifest_module._candidate_basin_manifest(candidate, output_uri=_OUTPUT_URI, orchestration_run_id=run_id)
        for candidate in evidenced
    ]
    basins = _cohort_basins(candidates, restart_stage=stage or "forecast")
    for basin, manifest in zip(basins, manifests, strict=True):
        basin.pop("restart_stage")
        basin["orchestration_run_id"] = run_id
        basin["state_evidence"] = manifest["state_evidence"]
        for key in ("restart_stage", "manual_retry_attempt", "retry_attempt", "durable_shud_output_reused"):
            if key in manifest:
                basin[key] = manifest[key]
    return basins, manifests


def _new_stages(client: Any, before: int) -> list[str]:
    return [str(submission.get("stage")) for submission in client.submissions[before:]]


def _state_save_failure_pass(tmp_path: Path, member_count: int, *, error_code: str | None = None) -> Any:
    """Pass 1: every member's forecast succeeds, the cohort's state_save_qc fails for good.

    ``error_code=None``: a transient failure exhausts ``max_retries=1`` (``permanently_failed``
    after two attempts); a non-transient task code is ``permanently_failed`` at once.  The
    third state_save_qc attempt (pass 2) succeeds.
    """

    candidates = [_candidate(index) for index in range(member_count)]
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    client = _Runtime(
        failures_before_success_by_stage={"state_save_qc": 1 if error_code else 2},
        array_results_by_stage={
            "state_save_qc": (
                [["failed"] * member_count, ["succeeded"] * member_count]
                if error_code
                else [["failed"] * member_count, ["failed"] * member_count, ["succeeded"] * member_count]
            )
        },
        task_error_codes={("state_save_qc", 0): error_code} if error_code else None,
    )
    _run_pass(tmp_path, repository, client, _cohort_basins(candidates), max_retries=1)
    master = _cohort_run_id("forecast", candidates)
    failed = [
        row
        for row in repository.query_pipeline_jobs_by_run(master)
        if row.get("stage") == "state_save_qc" and row.get("status") == "permanently_failed"
    ]
    assert failed, "pass 1 must leave the cohort's state_save_qc permanently failed"
    return repository, client, candidates, master


# --- 1. the incident: state_save_qc-only failure -------------------------------------------


@pytest.mark.parametrize(
    "error_code",
    [None, "STATE_SAVE_QC_TASK_FAILED"],
    ids=["transient_retries_exhausted", "non_transient_permanent"],
)
def test_single_model_state_save_qc_marker_restarts_only_state_save_qc(tmp_path: Path, error_code: str | None) -> None:
    repository, client, candidates, master = _state_save_failure_pass(tmp_path, 1, error_code=error_code)
    # The failure is permanent either way: the marker is the operator's authority.
    (blocked,) = _decisions(repository, candidates)
    assert (blocked.action, blocked.reason) == ("blocked", "permanent_failure_guard")
    _mark(repository, master)

    (decision,) = _decisions(repository, candidates)
    assert (decision.action, decision.reason) == ("retry", "manual_retry_requested")
    assert decision.evidence["restart_stage"] == "state_save_qc"
    assert decision.evidence["native_shud_resubmitted"] is False
    assert decision.evidence["durable_shud_output_reused"] is True
    # Attempt accounting is the marker's, unchanged (pinned against origin/master 626f53985).
    previous = 1 if error_code is None else 0
    assert decision.evidence["manual_retry"]["previous_attempt"] == previous
    assert decision.evidence["manual_retry"]["new_attempt"] == previous + 1
    assert decision.evidence["retry_policy"]["attempt"] == previous + 1

    basins, (manifest,) = _pass_two_basins(candidates, [decision])
    assert manifest["restart_stage"] == "state_save_qc"
    assert manifest["manual_retry_attempt"] == previous + 1
    before = len(client.submissions)
    result = _run_pass(tmp_path, repository, client, basins, max_retries=0)

    assert _new_stages(client, before) == ["state_save_qc"]
    assert [(stage.stage, stage.status) for stage in result.stages] == [("state_save_qc", "succeeded")]
    assert _decision(repository, candidates[0]).action == "skip"


def test_marker_on_the_model_less_cohort_master_restarts_one_state_save_qc_cohort(tmp_path: Path) -> None:
    """The incident shape at cohort size: no member's forecast is recomputed."""

    repository, client, candidates, master = _state_save_failure_pass(tmp_path, 3)
    assert master.startswith("cycle_gfs_") and "_cohort_" in master
    assert all(row.get("model_id") in (None, "") for row in repository.query_pipeline_jobs_by_run(master))
    _mark(repository, master)

    decisions = _decisions(repository, candidates)
    assert {(decision.reason, decision.evidence.get("restart_stage")) for decision in decisions} == {
        ("manual_retry_requested", "state_save_qc")
    }
    basins, manifests = _pass_two_basins(candidates, decisions)
    assert [manifest["restart_stage"] for manifest in manifests] == ["state_save_qc"] * 3
    assert len({basin["orchestration_run_id"] for basin in basins}) == 1
    forecasts_before = client.stage_submissions("forecast")
    before = len(client.submissions)
    _run_pass(tmp_path, repository, client, basins, max_retries=0)

    assert _new_stages(client, before) == ["state_save_qc"]
    assert client.stage_submissions("state_save_qc")[-1] == [candidate.model_id for candidate in candidates]
    assert client.stage_submissions("forecast") == forecasts_before
    assert {_decision(repository, candidate).action for candidate in candidates} == {"skip"}


# --- 2. forecast failure: only with the forcing witness ------------------------------------


def _plant_forcing_witness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, candidate: Any) -> None:
    """The producer's sidecar + package manifest for this candidate, in the chain's own store."""

    object_root = tmp_path / "object-store"
    monkeypatch.setenv("OBJECT_STORE_ROOT", str(object_root))
    monkeypatch.setenv("OBJECT_STORE_PREFIX", "s3://nhms")
    store = LocalObjectStore(object_root, "s3://nhms")
    package_dir = f"forcing/gfs/{_CYCLE}/{candidate.basin_version_id}/{candidate.model_id}"
    store.write_bytes_atomic(f"{package_dir}/forcing_package.json", b'{"schema_version": "nhms.forcing_package.v1"}')
    store.write_bytes_atomic(
        f"{package_dir}/forcing_version_record.json",
        json.dumps(
            {"forcing_package_uri": f"s3://nhms/{package_dir}/", "forcing_version_id": candidate.forcing_version_id}
        ).encode("utf-8"),
    )


@pytest.mark.parametrize("witness", [True, False], ids=["witness_found", "witness_missing"])
def test_forecast_failure_marker_restarts_at_forecast_only_with_the_forcing_witness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, witness: bool
) -> None:
    (candidate,) = candidates = [_candidate(0)]
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    client = _Runtime(fail_stage="forecast", array_results_by_stage={"forecast": [["failed"], ["succeeded"]]})
    _run_pass(tmp_path, repository, client, _cohort_basins(candidates), max_retries=0)
    if witness:
        _plant_forcing_witness(tmp_path, monkeypatch, candidate)
    else:
        monkeypatch.setenv("OBJECT_STORE_ROOT", str(tmp_path / "object-store"))
    _mark(repository, _cohort_run_id("forecast", candidates))

    (decision,) = _decisions(repository, candidates)
    # Never a blocker: the marker's decision is a retry either way.
    assert (decision.action, decision.reason) == ("retry", "manual_retry_requested")
    basins, (manifest,) = _pass_two_basins(candidates, [decision])
    before = len(client.submissions)
    _run_pass(tmp_path, repository, client, basins, max_retries=0)

    if witness:
        assert decision.evidence["restart_stage"] == "forecast"
        assert decision.evidence["native_shud_resubmitted"] is True
        assert decision.evidence["forcing_provenance"]["source"] == "object_store_sidecar"
        assert manifest["restart_stage"] == "forecast"
        assert _new_stages(client, before)[0] == "forecast"
        assert "convert" not in _new_stages(client, before)
    else:
        for key in ("restart_stage", "restart_from_stage", _ADDED):
            assert key not in decision.evidence, key
        assert decision.evidence[_DROPPED] == {"restart_stage": "forecast", "reason": "forcing_version_row_absent"}
        assert "restart_stage" not in manifest
        assert _new_stages(client, before)[:3] == ["convert", "forcing", "forecast"]


# #2670: ``FORCING_CHECKSUM_READ_FAILED`` is what the runtime reports for a direct-grid
# package whose declared member (``.tsd.forc``, a station CSV) is missing or unreadable.
_FORCING_INPUT_CODES = [
    "FORCING_PACKAGE_CHECKSUM_MISMATCH",
    "FORCING_FILE_NOT_STAGED",
    "SHUD_FORCING_CSV_MISSING",
    "FORCING_CHECKSUM_READ_FAILED",
]


@pytest.mark.parametrize("error_code", _FORCING_INPUT_CODES)
def test_forcing_input_forecast_failure_marker_regenerates_forcing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    """A forecast failure the runtime raised for a bad forcing package keeps the full chain.

    The witness (sidecar + package manifest) exists, so the witness guard would pass and
    a ``forecast`` restart would re-stage the SAME corrupt package; only the full chain
    regenerates it (``workers/forcing_producer/producer.py`` atomic package writes).
    """

    (candidate,) = candidates = [_candidate(0)]
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    client = _Runtime(
        fail_stage="forecast",
        array_results_by_stage={"forecast": [["failed"], ["succeeded"]]},
        task_error_codes={("forecast", 0): error_code},
    )
    _run_pass(tmp_path, repository, client, _cohort_basins(candidates), max_retries=0)
    _plant_forcing_witness(tmp_path, monkeypatch, candidate)
    _mark(repository, _cohort_run_id("forecast", candidates))

    (decision,) = _decisions(repository, candidates)
    assert (decision.action, decision.reason) == ("retry", "manual_retry_requested")
    assert decision.evidence["failure"]["stage"] == "forecast"
    for key in ("restart_stage", "restart_from_stage", _ADDED, _DROPPED):
        assert key not in decision.evidence, key
    assert decision.evidence[_FORCING_INPUT] is True
    basins, (manifest,) = _pass_two_basins(candidates, [decision])
    assert "restart_stage" not in manifest
    before = len(client.submissions)
    _run_pass(tmp_path, repository, client, basins, max_retries=0)

    assert _new_stages(client, before)[:3] == ["convert", "forcing", "forecast"]


# --- 3. fail-closed pins: no provable own output, convert/forcing, cold start ---------------


def _seed_failed_downstream(
    tmp_path: Path, *, forecast_rows: list[dict[str, Any]], failed_row: dict[str, Any]
) -> tuple[FileOrchestrationJournalRepository, Any]:
    candidate = _candidate(0)
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    repository.ensure_forecast_cycle(source_id="gfs", cycle_time=candidate.cycle_time_utc)
    for row in [*forecast_rows, failed_row]:
        repository.upsert_pipeline_job({"cycle_id": _CYCLE_ID, "retry_count": 0, **row})
    return repository, candidate


def _assert_full_chain(decision: Any) -> None:
    assert (decision.action, decision.reason) == ("retry", "manual_retry_requested")
    for key in _RESTART_KEYS:
        assert key not in decision.evidence, key
    candidate_manifest = manifest_module._candidate_basin_manifest(
        replace(_candidate(0), state_evidence=dict(decision.evidence)), output_uri=_OUTPUT_URI
    )
    assert "restart_stage" not in candidate_manifest


_STATE_SAVE_FAILED = {
    "job_id": "job_cycle_gfs_2026050100_forecast_cohort_000000000000_state_save_qc",
    "run_id": "cycle_gfs_2026050100_forecast_cohort_000000000000",
    "job_type": "save_state_snapshot_array",
    "stage": "state_save_qc",
    "model_id": None,
    "status": "permanently_failed",
    "slurm_job_id": "950",
    "error_code": "STATE_SAVE_QC_TASK_FAILED",
    "finished_at": "2026-05-01T02:00:00Z",
}


_OWN_STATE_SAVE_FAILED = {
    **_STATE_SAVE_FAILED,
    "job_id": "job_fcst_gfs_2026050100_model_0_state_save_qc",
    "run_id": "fcst_gfs_2026050100_model_0",
    "job_type": "save_state_snapshot",
    "model_id": "model_0",
}


def test_only_an_incomplete_membership_forecast_success_runs_the_full_chain(tmp_path: Path) -> None:
    """Pin: the only forecast success is a cohort row whose recorded membership is ``incomplete``.

    The failure is the candidate's own (its per-model state_save_qc row), so the marker's
    decision is reached; the forecast success it would restart from cannot be attributed.
    """

    members = _members_with_blank_model([_candidate(index) for index in range(3)])
    forecast_master = {
        "job_id": "job_cycle_gfs_2026050100_forecast_cohort_000000000000_forecast",
        "run_id": _STATE_SAVE_FAILED["run_id"],
        "job_type": "run_shud_forecast_array",
        "stage": "forecast",
        "model_id": None,
        "status": "succeeded",
        "slurm_job_id": "940",
        "finished_at": "2026-05-01T01:00:00Z",
        "cohort_members": members,
    }
    repository, candidate = _seed_failed_downstream(
        tmp_path, forecast_rows=[forecast_master], failed_row=_OWN_STATE_SAVE_FAILED
    )
    _mark(repository, "fcst_gfs_2026050100_model_0")

    state = FileOrchestrationJournalRepository(repository.root).candidate_state(
        source_id="gfs",
        cycle_time=candidate.cycle_time_utc,
        model_id=candidate.model_id,
        run_id=candidate.run_id,
        forcing_version_id=candidate.forcing_version_id,
        candidate_id=candidate.candidate_id,
        retry_limit=1,
    )
    assert state is not None
    assert {job.get("cohort_membership") for job in state["pipeline_jobs"] if job.get("stage") == "forecast"} == {
        "incomplete"
    }
    _assert_full_chain(_decision(repository, candidate))


def test_downstream_failure_without_own_forecast_output_runs_the_full_chain(tmp_path: Path) -> None:
    """Pin: a failed state_save_qc naming the model, but no forecast success and no hydro success."""

    repository, candidate = _seed_failed_downstream(tmp_path, forecast_rows=[], failed_row=_OWN_STATE_SAVE_FAILED)
    _mark(repository, "fcst_gfs_2026050100_model_0")

    _assert_full_chain(_decision(repository, candidate))


@pytest.mark.parametrize("stage", ["convert", "forcing"])
def test_convert_or_forcing_failure_marker_is_unchanged(tmp_path: Path, stage: str) -> None:
    """Pin: an upstream failure keeps the full chain, exactly as before."""

    failed = {
        **_STATE_SAVE_FAILED,
        "job_id": f"job_fcst_gfs_2026050100_model_0_{stage}",
        "run_id": "fcst_gfs_2026050100_model_0",
        "job_type": "convert_canonical" if stage == "convert" else "produce_forcing_array",
        "stage": stage,
        "model_id": "model_0",
        "error_code": "SLURM_JOB_FAILED",
    }
    repository, candidate = _seed_failed_downstream(tmp_path, forecast_rows=[], failed_row=failed)
    _mark(repository, "fcst_gfs_2026050100_model_0")

    decision = _decision(repository, candidate)
    assert decision.evidence["failure"]["stage"] == stage
    _assert_full_chain(decision)


def test_cold_start_quarantined_marker_keeps_its_forced_forecast_restart(tmp_path: Path) -> None:
    """Pin: the quarantine's forced native forecast rerun, with no added-stage marker."""

    own_forecast = {
        "job_id": "job_fcst_gfs_2026050100_model_0_forecast",
        "run_id": "fcst_gfs_2026050100_model_0",
        "job_type": "run_shud_forecast",
        "stage": "forecast",
        "model_id": "model_0",
        "status": "succeeded",
        "slurm_job_id": "900",
        "finished_at": "2026-05-01T01:00:00Z",
    }
    failed = {**_OWN_STATE_SAVE_FAILED, "error_code": "COLD_START_QUARANTINED"}
    repository, candidate = _seed_failed_downstream(tmp_path, forecast_rows=[own_forecast], failed_row=failed)
    _mark(repository, "fcst_gfs_2026050100_model_0")

    decision = _decision(repository, candidate)
    assert (decision.action, decision.reason) == ("retry", "manual_retry_requested")
    assert decision.evidence["restart_stage"] == "forecast"
    assert decision.evidence["native_shud_resubmitted"] is True
    assert decision.evidence["force_native_shud_rerun"] is True
    assert _ADDED not in decision.evidence
    assert _DROPPED not in decision.evidence


# --- 4. the strict warm-start lane (real scheduler candidate construction) ------------------


def _strict_rows(error_code: str) -> list[dict[str, Any]]:
    base = {"run_id": "fcst_gfs_2026052100_model_a", "cycle_id": "gfs_2026052100", "model_id": "model_a"}
    return [
        {
            **base,
            "job_id": "job_fcst_gfs_2026052100_model_a_forecast",
            "stage": "forecast",
            "job_type": "run_shud_forecast_array",
            "status": "succeeded",
            "slurm_job_id": "700",
            "retry_count": 0,
            "finished_at": "2026-05-21T01:00:00Z",
        },
        {
            **base,
            "job_id": "job_fcst_gfs_2026052100_model_a_state_save_qc",
            "stage": "state_save_qc",
            "job_type": "save_state_snapshot",
            "status": "permanently_failed",
            "slurm_job_id": "701",
            "retry_count": 0,
            "error_code": error_code,
            "finished_at": "2026-05-21T02:00:00Z",
        },
    ]


def _strict_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, error_code: str, witness: bool) -> Any:
    from tests.test_production_scheduler import _budget_pass, _seed_budget_journal

    root, scheduler = _seed_budget_journal(monkeypatch, tmp_path, _strict_rows(error_code))
    assert os.environ["NHMS_REQUIRE_FORECAST_WARM_START"] == "true"
    if not witness:
        for path in Path(os.environ["OBJECT_STORE_ROOT"]).rglob("forcing_*.json"):
            path.unlink()
    _mark(FileOrchestrationJournalRepository(root), "fcst_gfs_2026052100_model_a")
    _selected, candidates, blocked, _skipped = _budget_pass(scheduler())
    return candidates, blocked


@pytest.mark.parametrize("witness", [True, False], ids=["witness_found", "witness_missing"])
def test_strict_lane_never_blocks_a_manual_restart_stage_it_added(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, witness: bool
) -> None:
    """The strict upgrade rewrites the added ``state_save_qc`` restart to ``forecast``.

    With the witness that forecast restart stands; without it the witness consultation
    would block, so the manual retry falls back to the full chain instead.
    ``witness_found`` is a pin: origin reaches the same forecast restart by upgrading the
    full-chain manual retry; ``witness_missing`` is the behavior change (origin: blocked).
    """

    candidates, blocked = _strict_pass(tmp_path, monkeypatch, error_code="STATE_SAVE_QC_TASK_FAILED", witness=witness)

    assert blocked == []
    (candidate,) = candidates
    evidence = candidate.state_evidence
    if witness:
        assert evidence["reason"] == "strict_warm_start_retry_run_manifest_mismatch"
        assert evidence["restart_stage"] == "forecast"
        assert evidence["manual_retry"]["marker"] is True
    else:
        assert (evidence["decision"], evidence["reason"]) == ("manual_retry", "manual_retry_requested")
        assert "restart_stage" not in evidence
        assert evidence[_DROPPED] == {"restart_stage": "state_save_qc", "reason": "forcing_version_row_absent"}
        assert scheduler_module._candidate_restart_stage(candidate) is None


def test_strict_lane_cold_start_manual_retry_keeps_its_blocker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Pin: the pre-existing forced ``forecast`` of a cold-start quarantine is not rescued."""

    candidates, blocked = _strict_pass(tmp_path, monkeypatch, error_code="COLD_START_QUARANTINED", witness=False)

    assert candidates == []
    (item,) = blocked
    assert item.state_evidence["reason"] == "forcing_version_row_absent"
    assert _DROPPED not in item.state_evidence


def test_manifest_matching_candidate_construction_keeps_the_state_save_qc_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The added ``state_save_qc`` restart survives the REAL ``_build_candidates``.

    Strict lane, but the run's own ``runs/<run_id>/input/manifest.json`` records the
    initial state the strict lineage selects, so the post-decision upgrade leaves the
    decision alone (``_terminal_decision_run_manifest_matches_strict_warm_start``) and the
    built candidate -- and the chain manifest built from it -- restart at ``state_save_qc``.
    (Warm start not required is no separate lane here: with the ``state_save_qc`` terminal
    the incomplete pipeline still takes the strict evidence, ``scheduler_core`` ~850.)
    The first pass reads the selected state from the real strict evidence, never by hand.
    """

    from tests.test_production_scheduler import _budget_pass, _seed_budget_journal

    root, scheduler = _seed_budget_journal(monkeypatch, tmp_path, _strict_rows("STATE_SAVE_QC_TASK_FAILED"))
    _mark(FileOrchestrationJournalRepository(root), "fcst_gfs_2026052100_model_a")
    _selected, (mismatched,), _blocked, _skipped = _budget_pass(scheduler())
    assert mismatched.state_evidence["reason"] == "strict_warm_start_retry_run_manifest_mismatch"
    selected_state = mismatched.state_evidence["strict_warm_start"]["candidate_state"]
    run_manifest = Path(os.environ["OBJECT_STORE_ROOT"]) / "runs" / mismatched.run_id / "input" / "manifest.json"
    run_manifest.parent.mkdir(parents=True)
    run_manifest.write_text(json.dumps({"initial_state": selected_state}), encoding="utf-8")

    _selected, candidates, blocked, skipped = _budget_pass(scheduler())

    assert (blocked, skipped) == ([], [])
    (candidate,) = candidates
    evidence = candidate.state_evidence
    assert (evidence["decision"], evidence["reason"]) == ("manual_retry", "manual_retry_requested")
    assert evidence[_ADDED] is True
    assert evidence["run_manifest_initial_state"]["state_id"] == selected_state["state_id"]
    assert scheduler_module._candidate_restart_stage(candidate) == "state_save_qc"
    manifest = manifest_module._candidate_basin_manifest(candidate, output_uri=_OUTPUT_URI)
    assert manifest["restart_stage"] == "state_save_qc"
    assert manifest["durable_shud_output_reused"] is True


# --- 4b. the strict lane keeps a forcing-input full-chain manual retry (#2670) --------------


def _strict_forecast_failure_rows(error_code: str) -> list[dict[str, Any]]:
    """The candidate's forecast failed for good with ``error_code``; nothing ran after it."""

    (forecast, _state_save_qc) = _strict_rows(error_code)
    return [{**forecast, "status": "permanently_failed", "error_code": error_code}]


def _strict_forecast_failure_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, error_code: str) -> Any:
    """Production shape of #2670: strict lane, the run manifest never reached the object store.

    The runtime rejects the forcing package before ``_persist_manifest``, so
    ``runs/<run_id>/input/manifest.json`` exists in the workspace only, and the workspace
    root is not the object-store root.  The forcing witness IS present (the package
    exists, its content is bad), so nothing but the decision itself keeps the full chain.
    """

    from tests.test_production_scheduler import _budget_pass, _seed_budget_journal

    root, scheduler = _seed_budget_journal(monkeypatch, tmp_path, _strict_forecast_failure_rows(error_code))
    assert os.environ["NHMS_REQUIRE_FORECAST_WARM_START"] == "true"
    object_root = Path(os.environ["OBJECT_STORE_ROOT"])
    assert Path(os.environ["WORKSPACE_ROOT"]) != object_root
    assert not (object_root / "runs" / "fcst_gfs_2026052100_model_a" / "input" / "manifest.json").exists()
    assert list(object_root.rglob("forcing_version_record.json")), "the forcing witness must be present"
    repository = FileOrchestrationJournalRepository(root)
    _mark(repository, "fcst_gfs_2026052100_model_a")
    _selected, candidates, blocked, skipped = _budget_pass(scheduler())
    assert (blocked, skipped) == ([], [])
    (candidate,) = candidates
    return repository, candidate


def _strict_next_pass_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, repository: FileOrchestrationJournalRepository, candidate: Any
) -> tuple[dict[str, Any], list[str]]:
    """The chain pass the scheduler would run for this built candidate: (manifest, submitted stages).

    The basin is the REAL candidate manifest under the scheduler's own cohort run id.  The
    copyback root is unset because the Slurm double writes no run tree to copy back; that
    step runs after the forecast and decides nothing about which stages are submitted.
    """

    from tests.test_orchestration_chain import _orchestrator

    stage = scheduler_module._candidate_restart_stage(candidate)
    run_id = scheduler_module._candidate_execution_cohort_run_id_for_candidate(
        "gfs", candidate.cycle_time_utc, scheduler_module._candidate_restart_cohort_key(stage), candidate
    )
    manifest = manifest_module._candidate_basin_manifest(
        candidate, output_uri=f"s3://nhms/runs/{candidate.run_id}/output/", orchestration_run_id=run_id
    )
    monkeypatch.delenv("NHMS_OBJECT_STORE_COPYBACK_ROOT")
    client = _Runtime()
    orchestrator = _orchestrator(
        tmp_path,
        repository,
        client,
        terminal_stage="state_save_qc",
        retry_service=FileJournalRetryService(repository, RetryConfig(max_retries=0, backoff_schedule=[0])),
    )
    orchestrator.orchestrate_cycle("gfs", "2026052100", [dict(manifest)])
    return manifest, _new_stages(client, 0)


@pytest.mark.parametrize("error_code", _FORCING_INPUT_CODES)
def test_strict_lane_keeps_a_forcing_input_manual_retry_full_chain(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    """The strict upgrade must not turn the forcing-input full chain into a ``forecast`` restart.

    Pre-#2670 the upgrade saw no run manifest, rewrote the stage-less retry to
    ``strict_warm_start_retry_run_manifest_mismatch`` / ``forecast``, the witness passed
    (the package exists) and the same bad package was re-staged.
    """

    repository, candidate = _strict_forecast_failure_pass(tmp_path, monkeypatch, error_code=error_code)

    evidence = candidate.state_evidence
    assert (evidence["decision"], evidence["reason"]) == ("manual_retry", "manual_retry_requested")
    assert evidence["reason"] != _UPGRADED
    assert evidence["failure"]["stage"] == "forecast"
    assert evidence[_FORCING_INPUT] is True
    for key in ("restart_stage", "restart_from_stage", _ADDED, _DROPPED):
        assert key not in evidence, key
    assert scheduler_module._candidate_restart_stage(candidate) is None

    manifest, stages = _strict_next_pass_stages(tmp_path, monkeypatch, repository, candidate)
    assert "restart_stage" not in manifest
    assert stages[:3] == ["convert", "forcing", "forecast"]


def test_strict_lane_non_forcing_input_forecast_failure_keeps_its_forecast_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pin: a forecast failure that is not a forcing-input failure is not rescued (#2670).

    Its #2600 ``forecast`` restart passes the upgrade and the witness as before, carries
    no forcing-input marker, and the next pass starts at ``forecast``.
    """

    repository, candidate = _strict_forecast_failure_pass(tmp_path, monkeypatch, error_code="SHUD_FAILED")

    evidence = candidate.state_evidence
    assert (evidence["decision"], evidence["reason"]) == ("manual_retry", "manual_retry_requested")
    assert evidence["restart_stage"] == "forecast"
    assert evidence["native_shud_resubmitted"] is True
    assert evidence[_ADDED] is True
    assert _FORCING_INPUT not in evidence

    manifest, stages = _strict_next_pass_stages(tmp_path, monkeypatch, repository, candidate)
    assert manifest["restart_stage"] == "forecast"
    assert stages[0] == "forecast"
    assert "convert" not in stages and "forcing" not in stages


def test_strict_lane_stage_added_manual_retry_carries_no_forcing_input_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pin: the #2600 added ``state_save_qc`` restart is still upgraded to ``forecast`` (#2670)."""

    candidates, blocked = _strict_pass(tmp_path, monkeypatch, error_code="STATE_SAVE_QC_TASK_FAILED", witness=True)

    assert blocked == []
    (candidate,) = candidates
    assert candidate.state_evidence["reason"] == _UPGRADED
    assert candidate.state_evidence["restart_stage"] == "forecast"
    assert _FORCING_INPUT not in candidate.state_evidence


_UPGRADED_DECISION = CandidateStateDecision("retry", _UPGRADED, {"restart_stage": "forecast"})


@pytest.mark.parametrize(
    "pre_upgrade",
    [
        None,
        CandidateStateDecision("retry", "manual_retry_requested", {}),
        CandidateStateDecision("retry", "manual_retry_requested", {_FORCING_INPUT: "true"}),
        CandidateStateDecision("retry", "manual_retry_requested", {_FORCING_INPUT: True, "restart_stage": "forecast"}),
        CandidateStateDecision(
            "retry", "manual_retry_requested", {_FORCING_INPUT: True, "restart_from_stage": "download"}
        ),
        CandidateStateDecision("blocked", "permanent_failure_guard", {_FORCING_INPUT: True}),
    ],
    ids=["none", "no_marker", "marker_not_true", "restart_stage", "restart_from_stage", "not_a_retry"],
)
def test_forcing_input_strict_recovery_leaves_every_other_decision_to_the_upgrade(pre_upgrade: Any) -> None:
    """Only a stage-less ``retry`` carrying the marker is restored (#2670 review focus 3)."""

    recovered = scheduler_candidates_module._manual_retry_forcing_input_strict_recovery(pre_upgrade, _UPGRADED_DECISION)

    assert recovered is _UPGRADED_DECISION


def test_forcing_input_strict_recovery_restores_the_marked_stage_less_retry() -> None:
    pre_upgrade = CandidateStateDecision("retry", "manual_retry_requested", {_FORCING_INPUT: True})

    recovered = scheduler_candidates_module._manual_retry_forcing_input_strict_recovery(pre_upgrade, _UPGRADED_DECISION)

    assert recovered is pre_upgrade


@pytest.mark.parametrize(
    ("error_code", "expected"),
    [
        ("FORCING_CHECKSUM_READ_FAILED", True),
        ("DIRECT_GRID_FORCING_CSV_TOO_LARGE", True),
        ("DIRECT_GRID_TSD_FORC_TOO_LARGE", False),
        ("DIRECT_GRID_TSD_FORC_TOO_MANY_LINES", False),
        ("DIRECT_GRID_TSD_FORC_LINE_TOO_LONG", False),
        ("SHUD_FAILED", False),
    ],
)
def test_forcing_input_matcher_covers_what_its_docstring_names(error_code: str, expected: bool) -> None:
    """The missing-member code matches; the real ``.tsd.forc`` size limits do not (#2670)."""

    assert _forcing_input_failure({"error_code": error_code}) is expected


@pytest.mark.parametrize("strict", [False, True], ids=["none_lane", "strict_lane"])
def test_automatic_lane_never_retries_a_forcing_input_forecast_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, strict: bool
) -> None:
    """Audit pin (#2670): without a marker the failure is permanent on both lanes.

    No forcing-input code is transient (``retry.TRANSIENT_ERROR_CODES``), so the ladder
    stops at the permanent-failure guard before ``retry_failed_candidate`` could pick its
    ``forecast`` restart: the automatic lane emits no retry for the upgrade to rewrite.
    """

    error_code = "FORCING_PACKAGE_CHECKSUM_MISMATCH"
    if strict:
        from tests.test_production_scheduler import _budget_pass, _seed_budget_journal

        _root, scheduler = _seed_budget_journal(monkeypatch, tmp_path, _strict_forecast_failure_rows(error_code))
        _selected, candidates, blocked, _skipped = _budget_pass(scheduler())
        assert candidates == []
        (item,) = blocked
        evidence = item.state_evidence
    else:
        candidates = [_candidate(0)]
        repository = FileOrchestrationJournalRepository(tmp_path / "journal")
        client = _Runtime(
            fail_stage="forecast",
            array_results_by_stage={"forecast": [["failed"]]},
            task_error_codes={("forecast", 0): error_code},
        )
        _run_pass(tmp_path, repository, client, _cohort_basins(candidates), max_retries=0)
        _plant_forcing_witness(tmp_path, monkeypatch, candidates[0])
        (decision,) = _decisions(repository, candidates)
        assert decision.action == "blocked"
        evidence = decision.evidence

    assert evidence["reason"] == "permanent_failure_guard"
    assert evidence["failure"]["reason_code"] == error_code
    assert evidence["retry_policy"]["automatic_retry_allowed"] is False
    assert evidence["retry_policy"]["manual_retry_required"] is True
    assert "restart_stage" not in evidence


# --- 4b'. a stage-less manual retry of a failed convert or forcing stays full-chain (#3619) --


class _CancelledConvert(_Runtime):
    """Every convert job ends ``cancelled`` (an operator ``scancel``); convert is a single job."""

    def get_job_status(self, job_id: str) -> dict[str, Any]:
        status = super().get_job_status(job_id)
        if status["stage"] == "convert" and status["status"] in {"failed", "succeeded"}:
            self.jobs[job_id]["status"] = status["status"] = "cancelled"
        return status


def _pre_forecast_failure(tmp_path: Path, stage: str, shape: str) -> tuple[Any, list[Any], dict[str, Any]]:
    """The real chain fails ``stage`` (``convert`` or ``forcing``) in one shape of #3619 task 0.2; the run is marked.

    ``shared``: three members, the model-less cohort row attributed by membership.
    ``one_model``: one candidate, its row names the model.  ``cancelled``: the convert
    row ends ``cancelled``.  ``retry_limit``: no retry service, so the row stays
    ``failed`` (a transient code); it is rewritten at the limit the decision reads (``retry_limit=1``).
    Returns (repository, candidates, the failed row the marker acted on).
    """

    members = 1 if shape == "one_model" else 3
    candidates = [_candidate(index) for index in range(members)]
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    # A transient code for the retry-limit shape, so the limit (not permanence) is what blocks.
    codes = {stage: "NODE_FAILURE"} if shape == "retry_limit" else None
    if stage == "convert":
        client = (
            _CancelledConvert() if shape == "cancelled" else _Runtime(fail_stage="convert", error_code_by_stage=codes)
        )
    else:
        client = _Runtime(
            fail_stage="forcing", array_results_by_stage={"forcing": ["failed"] * members}, error_code_by_stage=codes
        )
    _run_pass(
        tmp_path,
        repository,
        client,
        _cohort_basins(candidates, restart_stage="convert"),
        max_retries=None if shape == "retry_limit" else 0,
    )
    (failed,) = [row for row in repository.query_pipeline_jobs_by_cycle(_CYCLE_ID) if row.get("stage") == stage]
    expected_status = {"cancelled": "cancelled", "retry_limit": "failed"}.get(shape, "permanently_failed")
    assert failed["status"] == expected_status
    assert (failed.get("model_id") in (None, "")) is (members > 1)
    if shape == "retry_limit":
        repository.upsert_pipeline_job({**failed, "retry_count": 1})
        assert {_decision(repository, candidate).reason for candidate in candidates} == {"retry_limit_exhausted"}
    _mark(repository, str(failed["run_id"]))
    return repository, candidates, failed


def _assert_unmarked_manual_retry(repository: Any, candidate: Any, decision: Any, *, failed_stage: str | None) -> None:
    """Precondition of every "NOT written" case: the marker's own decision, on the failed stage the name says."""

    assert (decision.action, decision.reason) == ("retry", "manual_retry_requested")
    assert decision.evidence["manual_retry"]["marker"] is True
    state = _state(repository, candidate, retry_limit=1)
    assert _canonical_downstream_stage(_failed_stage(state)) == failed_stage
    assert _PRE_FORECAST not in decision.evidence


_PRE_FORECAST_SHAPES = [
    ("convert", "shared"),
    ("convert", "one_model"),
    ("convert", "cancelled"),
    ("convert", "retry_limit"),
    ("forcing", "shared"),
    ("forcing", "one_model"),
    ("forcing", "retry_limit"),
]


@pytest.mark.parametrize(("stage", "shape"), _PRE_FORECAST_SHAPES, ids=[f"{s}_{k}" for s, k in _PRE_FORECAST_SHAPES])
def test_a_stage_less_manual_retry_of_a_failed_convert_or_forcing_carries_the_pre_forecast_marker(
    tmp_path: Path, stage: str, shape: str
) -> None:
    """The marker is written for every shape whose failed stage resolves to ``convert`` / ``forcing`` (#3619).

    The decision stays the stage-less full chain of #2600 -- no restart key is added --
    and carries no #2670 forcing-input marker.
    """

    repository, candidates, _failed = _pre_forecast_failure(tmp_path, stage, shape)

    for candidate in candidates:
        decision = _decision(repository, candidate)
        assert (decision.action, decision.reason) == ("retry", "manual_retry_requested")
        state = _state(repository, candidate, retry_limit=1)
        assert _canonical_downstream_stage(_failed_stage(state)) == stage
        assert _manual_retry_own_forecast_output(candidate, state) is False
        assert decision.evidence[_PRE_FORECAST] is True
        assert _FORCING_INPUT not in decision.evidence
        _assert_full_chain(decision)


def test_a_marked_cancelled_forcing_row_resumes_at_forcing_before_the_marker_is_read(tmp_path: Path) -> None:
    """Measured (#3619 task 0.2(c)): the cancelled forcing shape never reaches the manual-retry builder.

    Its failed stage resolves to ``forcing`` (the state's explicit ``stage`` key), but with the
    convert succeeded the completed-stage resume answers first
    (``scheduler_state_decision.py``: ``resume_after_completed_stage`` precedes the marker rung),
    at an explicit ``forcing`` restart, marked or not.  (On the strict lane such an explicit
    pre-forecast restart is the #2439 exemption; not measured here.)  The layout where a
    cancelled forcing row IS the blocker is the next test.
    """

    repository, candidates, _failed = _pre_forecast_failure(tmp_path, "forcing", "shared")
    (forcing,) = [row for row in repository.query_pipeline_jobs_by_cycle(_CYCLE_ID) if row.get("stage") == "forcing"]
    repository.upsert_pipeline_job({**forcing, "status": "cancelled", "error_code": None})

    for candidate in candidates:
        decision = _decision(repository, candidate)
        state = _state(repository, candidate, retry_limit=1)
        assert _canonical_downstream_stage(_failed_stage(state)) == "forcing"
        assert (decision.action, decision.reason, decision.evidence["restart_stage"]) == (
            "retry",
            "resume_after_completed_stage",
            "forcing",
        )
        assert _PRE_FORECAST not in decision.evidence


@pytest.mark.parametrize("members", [3, 1], ids=["shared", "one_model"])
def test_an_unmarked_cancelled_forcing_row_behind_a_succeeded_convert_resumes_at_forcing_by_itself(
    tmp_path: Path, members: int
) -> None:
    """The unmarked leg of the test above (#3619 fix pass 1): no marker is needed, nothing is blocked.

    The real chain converts and fails forcing for good, then the forcing row is the operator's
    ``scancel`` (``cancelled``).  With no marker the ladder also runs the membership-unprovable
    rung before the completed-stage resume; the answer is still the automatic
    ``resume_after_completed_stage`` at ``forcing``, with no marker evidence of either kind.
    """

    candidates = [_candidate(index) for index in range(members)]
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    _run_pass(
        tmp_path,
        repository,
        _Runtime(fail_stage="forcing", array_results_by_stage={"forcing": ["failed"] * members}),
        _cohort_basins(candidates, restart_stage="convert"),
        max_retries=0,
    )
    rows = repository.query_pipeline_jobs_by_cycle(_CYCLE_ID)
    assert sorted((row["stage"], row["status"]) for row in rows) == [
        ("convert", "succeeded"),
        ("forcing", "permanently_failed"),
    ]
    (forcing,) = [row for row in rows if row.get("stage") == "forcing"]
    assert (forcing.get("model_id") in (None, "")) is (members > 1)
    repository.upsert_pipeline_job({**forcing, "status": "cancelled", "error_code": None})

    for candidate in candidates:
        decision = _decision(repository, candidate)
        state = _state(repository, candidate, retry_limit=1)
        assert _canonical_downstream_stage(_failed_stage(state)) == "forcing"
        assert (decision.action, decision.reason, decision.evidence["restart_stage"]) == (
            "retry",
            "resume_after_completed_stage",
            "forcing",
        )
        assert decision.evidence["retry_policy"].get("manual_retry_marker") is not True
        for key in (_PRE_FORECAST, _FORCING_INPUT, _ADDED):
            assert key not in decision.evidence, key


def test_a_marked_cancelled_forcing_row_behind_a_cancelled_convert_carries_the_pre_forecast_marker(
    tmp_path: Path,
) -> None:
    """The ``pcf.test_e6`` layout: a cancelled convert, then a cancelled forcing row, which the block names.

    Marked, the forcing row is released like a permanently failed one: the stage-less manual
    retry on the failed stage ``forcing`` (the state's explicit ``stage`` key; ``cancelled`` is
    no failed status), with the marker.
    """

    def _cancelled(stage: str, finished_at: str) -> dict[str, Any]:
        return {
            **_OWN_STATE_SAVE_FAILED,
            "job_id": f"job_fcst_gfs_2026050100_model_0_{stage}",
            "job_type": "convert_canonical" if stage == "convert" else "produce_forcing_array",
            "stage": stage,
            "status": "cancelled",
            "error_code": None,
            "finished_at": finished_at,
            "updated_at": finished_at,
        }

    repository, candidate = _seed_failed_downstream(
        tmp_path,
        forecast_rows=[_cancelled("convert", "2026-05-01T01:00:00Z")],
        failed_row=_cancelled("forcing", "2026-05-01T02:00:00Z"),
    )
    blocked = _decision(repository, candidate)
    assert (blocked.action, blocked.reason, blocked.evidence["pipeline_job_id"]) == (
        "blocked",
        "manual_retry_required_after_cancelled",
        "job_fcst_gfs_2026050100_model_0_forcing",
    )
    _mark(repository, "fcst_gfs_2026050100_model_0")

    decision = _decision(repository, candidate)

    assert (decision.action, decision.reason) == ("retry", "manual_retry_requested")
    assert _canonical_downstream_stage(_failed_stage(_state(repository, candidate, retry_limit=1))) == "forcing"
    assert decision.evidence[_PRE_FORECAST] is True
    _assert_full_chain(decision)


@pytest.mark.parametrize(
    "error_code", ["SHUD_FAILED", "FORCING_PACKAGE_CHECKSUM_MISMATCH"], ids=["stage_dropped", "forcing_input"]
)
def test_a_stage_less_manual_retry_of_a_failed_forecast_carries_no_pre_forecast_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    """A failed ``forecast`` is never marked, even stage-less (#3619).

    ``SHUD_FAILED`` without the forcing witness: #2600's added ``forecast`` restart is
    dropped, so the decision is stage-less on a failed forecast.  A forcing-input code:
    stage-less with the #2670 marker instead.
    """

    (candidate,) = candidates = [_candidate(0)]
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    client = _Runtime(
        fail_stage="forecast",
        array_results_by_stage={"forecast": [["failed"]]},
        task_error_codes={("forecast", 0): error_code},
    )
    _run_pass(tmp_path, repository, client, _cohort_basins(candidates), max_retries=0)
    monkeypatch.setenv("OBJECT_STORE_ROOT", str(tmp_path / "object-store"))
    _mark(repository, _cohort_run_id("forecast", candidates))

    decision = _decision(repository, candidate)

    _assert_unmarked_manual_retry(repository, candidate, decision, failed_stage="forecast")
    for key in ("restart_stage", "restart_from_stage"):
        assert key not in decision.evidence, key
    if error_code == "SHUD_FAILED":
        assert decision.evidence[_DROPPED] == {"restart_stage": "forecast", "reason": "forcing_version_row_absent"}
        assert _FORCING_INPUT not in decision.evidence
    else:
        assert decision.evidence[_FORCING_INPUT] is True


_OWN_FORECAST_SUCCEEDED = {
    "job_id": "job_fcst_gfs_2026050100_model_0_forecast",
    "run_id": "fcst_gfs_2026050100_model_0",
    "job_type": "run_shud_forecast",
    "stage": "forecast",
    "model_id": "model_0",
    "status": "succeeded",
    "slurm_job_id": "900",
    "finished_at": "2026-05-01T01:00:00Z",
}


@pytest.mark.parametrize("own_output", [True, False], ids=["durable_own_output", "no_own_output"])
def test_a_manual_retry_of_a_failed_state_save_qc_carries_no_pre_forecast_marker(
    tmp_path: Path, own_output: bool
) -> None:
    """With durable own output the marker restarts at the stage; without, it is stage-less -- unmarked either way."""

    repository, candidate = _seed_failed_downstream(
        tmp_path, forecast_rows=[_OWN_FORECAST_SUCCEEDED] if own_output else [], failed_row=_OWN_STATE_SAVE_FAILED
    )
    _mark(repository, "fcst_gfs_2026050100_model_0")

    decision = _decision(repository, candidate)

    _assert_unmarked_manual_retry(repository, candidate, decision, failed_stage="state_save_qc")
    assert _manual_retry_own_forecast_output(candidate, _state(repository, candidate, retry_limit=1)) is own_output
    if own_output:
        assert (decision.evidence["restart_stage"], decision.evidence[_ADDED]) == ("state_save_qc", True)
    else:
        _assert_full_chain(decision)


@pytest.mark.parametrize("stage", ["parse", "state_save_qc", "publish"])
@pytest.mark.parametrize("own_output", [True, False], ids=["durable_own_output", "no_own_output"])
def test_the_manual_retry_builder_never_marks_a_stage_after_forecast(stage: str, own_output: bool) -> None:
    """Builder seam, every post-forecast stage (#3619).

    ``parse`` / ``publish`` rows have no producer in the db-free file journal (its terminal
    stage is ``state_save_qc``), so the state is the builder's input mapping: the failed
    stage as the explicit key the journal state carries, own output as a durable hydro
    success.
    """

    from services.orchestrator.scheduler_state_failure import _manual_retry_state_evidence

    candidate = _candidate(0)
    state = {
        "failed_stage": stage,
        "pipeline_status": "permanently_failed",
        "error_code": "SLURM_JOB_FAILED",
        "retry_count": 0,
        "pipeline_jobs": [],
        **({"hydro_status": "succeeded"} if own_output else {}),
    }
    assert _manual_retry_own_forecast_output(candidate, state) is own_output

    evidence = _manual_retry_state_evidence(candidate, state, {})

    assert (evidence["decision"], evidence["reason"]) == ("manual_retry", "manual_retry_requested")
    assert evidence.get("restart_stage") == (stage if own_output else None)
    assert _PRE_FORECAST not in evidence


@pytest.mark.parametrize("stage", ["download", "unknown_stage"])
def test_a_manual_retry_whose_failed_stage_does_not_resolve_carries_no_pre_forecast_marker(
    tmp_path: Path, stage: str
) -> None:
    """``download`` is no chain stage alias; an unknown stage gains no marker either (#3619)."""

    failed = {
        **_OWN_STATE_SAVE_FAILED,
        "job_id": f"job_fcst_gfs_2026050100_model_0_{stage}",
        "job_type": "download_source_cycle" if stage == "download" else stage,
        "stage": stage,
        "error_code": "SLURM_JOB_FAILED",
    }
    repository, candidate = _seed_failed_downstream(tmp_path, forecast_rows=[], failed_row=failed)
    _mark(repository, "fcst_gfs_2026050100_model_0")

    decision = _decision(repository, candidate)

    assert _failed_stage(_state(repository, candidate, retry_limit=1)) == stage
    _assert_unmarked_manual_retry(repository, candidate, decision, failed_stage=None)
    _assert_full_chain(decision)


@pytest.mark.parametrize("stage", ["convert", "forcing"])
def test_a_candidate_whose_own_forecast_is_durable_gains_no_pre_forecast_marker(tmp_path: Path, stage: str) -> None:
    """The newest failed row the candidate sees is a convert / forcing row, but its own forecast succeeded (#3619).

    The failed-stage axis is scope-blind, so the row is a sibling cohort's or an older
    attempt's; a stage-less ``manual_retry`` would resume that forecast with no manifest
    check, so it must keep the strict upgrade -- no marker.
    """

    failed = {
        **_OWN_STATE_SAVE_FAILED,
        "job_id": f"job_fcst_gfs_2026050100_model_0_{stage}",
        "job_type": "convert_canonical" if stage == "convert" else "produce_forcing_array",
        "stage": stage,
        "error_code": "SLURM_JOB_FAILED",
    }
    repository, candidate = _seed_failed_downstream(
        tmp_path, forecast_rows=[_OWN_FORECAST_SUCCEEDED], failed_row=failed
    )
    _mark(repository, "fcst_gfs_2026050100_model_0")

    decision = _decision(repository, candidate)

    _assert_unmarked_manual_retry(repository, candidate, decision, failed_stage=stage)
    assert _manual_retry_own_forecast_output(candidate, _state(repository, candidate, retry_limit=1)) is True
    _assert_full_chain(decision)


def test_an_automatic_retry_of_a_failed_convert_carries_no_pre_forecast_marker(tmp_path: Path) -> None:
    """Only the manual-retry builder writes the marker: a convert failure with retries left retries unmarked."""

    candidates = [_candidate(index) for index in range(3)]
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    _run_pass(
        tmp_path,
        repository,
        _Runtime(fail_stage="convert", error_code_by_stage={"convert": "NODE_FAILURE"}),
        _cohort_basins(candidates, restart_stage="convert"),
        max_retries=None,
    )

    for candidate in candidates:
        decision = _decision(repository, candidate, retry_limit=3)
        state = _state(repository, candidate, retry_limit=3)
        assert _canonical_downstream_stage(_failed_stage(state)) == "convert"
        assert decision.action == "retry"
        assert decision.reason != "manual_retry_requested"
        assert decision.evidence["retry_policy"].get("manual_retry_marker") is not True
        assert _PRE_FORECAST not in decision.evidence


_STRICT_STATE_SAVE_ONLY = [
    {
        "run_id": "fcst_gfs_2026052100_model_a",
        "cycle_id": "gfs_2026052100",
        "model_id": "model_a",
        "job_id": "job_fcst_gfs_2026052100_model_a_state_save_qc",
        "stage": "state_save_qc",
        "job_type": "save_state_snapshot",
        "status": "permanently_failed",
        "slurm_job_id": "701",
        "retry_count": 0,
        "error_code": "STATE_SAVE_QC_TASK_FAILED",
        "finished_at": "2026-05-21T02:00:00Z",
    }
]


def test_strict_lane_still_upgrades_a_stage_less_post_forecast_manual_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A marked ``state_save_qc`` failure with no durable own output is stage-less AND still upgraded (#3619).

    The pre-forecast recovery must not widen to it: the strict upgrade rewrites it to the
    protected ``forecast`` rerun, as before (``job-retry-mechanism``).
    """

    from tests.test_production_scheduler import _budget_pass, _seed_budget_journal

    root, scheduler = _seed_budget_journal(monkeypatch, tmp_path, _STRICT_STATE_SAVE_ONLY)
    assert os.environ["NHMS_REQUIRE_FORECAST_WARM_START"] == "true"
    # The seeded cycle's hydro run is a durable success; the forecast output is made
    # unprovable, so #2600 adds no stage and the retry is stage-less.
    latest_path = root / "latest" / "gfs" / "2026052100" / "model_a.json"
    latest = json.loads(latest_path.read_text(encoding="utf-8"))
    latest["hydro_run"]["status"] = "failed"
    latest_path.write_text(json.dumps(latest), encoding="utf-8")
    _mark(FileOrchestrationJournalRepository(root), "fcst_gfs_2026052100_model_a")

    _selected, candidates, blocked, _skipped = _budget_pass(scheduler())

    assert blocked == []
    (candidate,) = candidates
    evidence = candidate.state_evidence
    assert (evidence["reason"], evidence["restart_stage"]) == (_UPGRADED, "forecast")
    assert evidence["manual_retry"]["marker"] is True
    assert evidence["failure"]["stage"] == "state_save_qc"
    for key in (_ADDED, _DROPPED, _PRE_FORECAST, _FORCING_INPUT):
        assert key not in evidence, key


_MARKED_PRE_UPGRADE = CandidateStateDecision(
    "retry",
    "manual_retry_requested",
    {"decision": "manual_retry", "reason": "manual_retry_requested", _PRE_FORECAST: True},
)
_STRICT_SELECTION = {"mode": "warm_continue", "candidate_state": {"state_id": "state_gfs_model_a_2026052100"}}


def test_pre_forecast_strict_recovery_restores_the_marked_stage_less_retry() -> None:
    """The real upgrade rewrites the marked retry; the recovery hands back the pre-upgrade object itself (#3619)."""

    upgraded = scheduler_candidates_module._upgrade_retry_for_strict_warm_start_manifest(
        _MARKED_PRE_UPGRADE, _STRICT_SELECTION
    )
    assert upgraded is not None and (upgraded.reason, upgraded.evidence["restart_stage"]) == (_UPGRADED, "forecast")

    recovered = scheduler_candidates_module._manual_retry_forcing_input_strict_recovery(_MARKED_PRE_UPGRADE, upgraded)

    assert recovered is _MARKED_PRE_UPGRADE
    for key in (
        "planned_retry_decision",
        "planned_retry_reason",
        "restart_stage",
        "restart_from_stage",
        "strict_warm_start",
        "native_shud_resubmitted",
    ):
        assert key not in recovered.evidence, key


@pytest.mark.parametrize(
    "pre_upgrade",
    [
        CandidateStateDecision("retry", "manual_retry_requested", {_PRE_FORECAST: "true"}),
        CandidateStateDecision("retry", "manual_retry_requested", {_PRE_FORECAST: 1}),
        CandidateStateDecision("retry", "manual_retry_requested", {_PRE_FORECAST: True, "restart_stage": "convert"}),
        CandidateStateDecision(
            "retry", "manual_retry_requested", {_PRE_FORECAST: True, "restart_from_stage": "forcing"}
        ),
        CandidateStateDecision("blocked", "permanent_failure_guard", {_PRE_FORECAST: True}),
    ],
    ids=["marker_str", "marker_int", "restart_stage", "restart_from_stage", "not_a_retry"],
)
def test_pre_forecast_strict_recovery_leaves_every_other_decision_to_the_upgrade(pre_upgrade: Any) -> None:
    """Only a stage-less ``retry`` whose marker ``is True`` is restored (#3619)."""

    recovered = scheduler_candidates_module._manual_retry_forcing_input_strict_recovery(pre_upgrade, _UPGRADED_DECISION)

    assert recovered is _UPGRADED_DECISION


# --- 4c. the model-package refresh retry refuses a forcing-input forecast failure (#2719) ---

_STRICT_RUN_ID = "fcst_gfs_2026052100_model_a"
_REFRESH_RETRY_FORCING_INPUT_CODES = [
    "FORCING_PACKAGE_CHECKSUM_MISMATCH",
    "FORCING_CHECKSUM_READ_FAILED",
    "SHUD_FORCING_CSV_MISSING",
    "FORCING_FAILED",
]


def _strict_changed_model_package_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, error_code: str
) -> tuple[list[Any], list[Any]]:
    """Strict lane, no marker: the failed forecast's run manifest names an OLD model package.

    The journal derives ``run_manifest_model_package`` only by reading the run manifest at
    ``hydro_run.run_manifest_uri`` from the object store, so the row records that URI and a
    manifest carrying the previous package URI is stored there.  The forcing witness is
    present (the package exists, its content is bad).  Returns (candidates, blocked).
    """

    from tests.test_production_scheduler import _budget_pass, _seed_budget_journal

    root, scheduler = _seed_budget_journal(monkeypatch, tmp_path, _strict_forecast_failure_rows(error_code))
    assert os.environ["NHMS_REQUIRE_FORECAST_WARM_START"] == "true"
    object_root = Path(os.environ["OBJECT_STORE_ROOT"])
    assert list(object_root.rglob("forcing_version_record.json")), "the forcing witness must be present"
    manifest_key = f"runs/{_STRICT_RUN_ID}/input/manifest.json"
    latest_path = root / "latest" / "gfs" / "2026052100" / "model_a.json"
    latest = json.loads(latest_path.read_text(encoding="utf-8"))
    latest["hydro_run"]["run_manifest_uri"] = f"s3://nhms/{manifest_key}"
    latest_path.write_text(json.dumps(latest), encoding="utf-8")
    LocalObjectStore(object_root, "s3://nhms").write_bytes_atomic(
        manifest_key,
        json.dumps({"model": {"model_package_uri": "s3://nhms/models/model_a/old-package/package/"}}).encode("utf-8"),
    )
    _selected, candidates, blocked, skipped = _budget_pass(scheduler())
    assert skipped == []
    return candidates, blocked


@pytest.mark.parametrize("error_code", _REFRESH_RETRY_FORCING_INPUT_CODES)
def test_strict_lane_changed_model_package_never_retries_a_forcing_input_forecast_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    """A changed model package cannot repair a rejected forcing package (#2719).

    Pre-#2719 the refresh retry answered before the permanent-failure guard and the
    candidate was resubmitted at ``forecast``, re-staging the same package.
    """

    candidates, blocked = _strict_changed_model_package_pass(tmp_path, monkeypatch, error_code=error_code)

    assert [(item.state_evidence.get("reason"), item.state_evidence.get("restart_stage")) for item in candidates] == []
    (item,) = blocked
    evidence = item.state_evidence
    assert evidence["reason"] == "permanent_failure_guard"
    assert evidence["failure"]["reason_code"] == error_code
    assert evidence["retry_policy"]["automatic_retry_allowed"] is False
    assert evidence["retry_policy"]["manual_retry_required"] is True
    assert "restart_stage" not in evidence
    assert "model_package_refresh" not in evidence


@pytest.mark.parametrize("error_code", ["SHUD_FAILED", "INVALID_MANIFEST"])
def test_strict_lane_changed_model_package_keeps_the_retry_of_a_non_forcing_input_forecast_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str
) -> None:
    """Pin (#2719): every other forecast failure keeps its refresh retry at ``forecast``.

    The reason is not asserted: the strict warm-start upgrade may rewrite it.
    """

    candidates, blocked = _strict_changed_model_package_pass(tmp_path, monkeypatch, error_code=error_code)

    assert blocked == []
    (candidate,) = candidates
    evidence = candidate.state_evidence
    assert evidence["restart_stage"] == "forecast"
    assert evidence["retry_policy"]["automatic_retry_allowed"] is True
    assert evidence["model_package_refresh"]["changed_fields"] == ["model_package_uri"]
    assert scheduler_module._candidate_restart_stage(candidate) == "forecast"


@pytest.mark.parametrize(
    ("error_code", "expected"),
    [
        ("FORCING_PACKAGE_CHECKSUM_MISMATCH", ("blocked", "permanent_failure_guard", None)),
        ("SHUD_FAILED", ("retry", "retry_after_model_package_refresh", "forecast")),
    ],
)
def test_run_manifest_written_by_the_chain_arms_the_refresh_retry_only_for_non_forcing_input_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error_code: str, expected: tuple[str, str, str | None]
) -> None:
    """None lane, nothing seeded by hand: the chain's own run manifest is the prior package (#2719).

    The chain stores the run manifest before it submits ``forecast``, so a forecast the
    runtime failed leaves a readable one behind.  When the registry then serves another
    package, a forcing-input failure stays blocked; ``SHUD_FAILED`` keeps its retry (pin).
    """

    (candidate,) = candidates = [_candidate(0)]
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    client = _Runtime(
        fail_stage="forecast",
        array_results_by_stage={"forecast": [["failed"]]},
        task_error_codes={("forecast", 0): error_code},
    )
    _run_pass(tmp_path, repository, client, _cohort_basins(candidates), max_retries=0)
    _plant_forcing_witness(tmp_path, monkeypatch, candidate)
    assert (tmp_path / "object-store" / "runs" / candidate.run_id / "input" / "manifest.json").is_file()
    refreshed = replace(candidate, model_package_uri="s3://nhms/models/model_0_refreshed.tar")

    decision = _decision(repository, refreshed)

    assert (decision.action, decision.reason, decision.evidence.get("restart_stage")) == expected
    assert decision.evidence["failure"]["reason_code"] == error_code
    assert decision.evidence["retry_policy"]["automatic_retry_allowed"] is (expected[0] == "retry")


# --- 4d. the raw-manifest repair retries refuse a forcing-input forecast failure (#2727) -----

_RAW_REPAIR_CHANNELS = ["repair_missing_raw_manifest", "retry_downstream_after_raw_repair"]
_RAW_MANIFEST_KEY = "raw/gfs/2026052100/manifest.json"


def _raw_repair_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, channel: str, rows: list[dict[str, Any]]
) -> tuple[list[Any], list[Any]]:
    """Strict lane: a failed candidate in the geometry of one raw-manifest repair channel.

    Both channels need a succeeded source-cycle ``download`` (a model-less cycle row);
    it finishes after the failure, which the after-repair channel requires.  The raw
    manifest is absent for ``repair_missing_raw_manifest`` and present for
    ``retry_downstream_after_raw_repair``.  The journal's cycle writers
    (``ensure_forecast_cycle``, ``update_forecast_cycle_status``) record no
    ``forecast_cycle.manifest_uri``; the hand-written seed does, and the journal read
    redacts a recorded one to a placeholder both channels abstain on, so it is dropped
    and the channels probe the default raw manifest key.
    The run manifest is the one the chain stored before it submitted ``forecast``: its
    ``initial_state`` is the recorded lead-12h token, the strict selection is lead 6h,
    so a retry that reaches the strict upgrade is rewritten to a ``forecast`` restart.
    The forcing witness is present and warm start is ready (the candidate is built).
    Returns (candidates, blocked).
    """

    from tests.test_production_scheduler import _budget_pass, _seed_budget_journal
    from tests.test_scheduler_backfill import _init_state_id_for

    download = {
        "run_id": "cycle_gfs_2026052100",
        "cycle_id": "gfs_2026052100",
        "model_id": None,
        "job_id": "job_cycle_gfs_2026052100_download_retry_1",
        "stage": "download",
        "job_type": "download_source_cycle",
        "status": "succeeded",
        "finished_at": "2026-05-21T03:00:00Z",
    }
    root, scheduler = _seed_budget_journal(monkeypatch, tmp_path, [*rows, download])
    assert os.environ["NHMS_REQUIRE_FORECAST_WARM_START"] == "true"
    latest_path = root / "latest" / "gfs" / "2026052100" / "model_a.json"
    latest = json.loads(latest_path.read_text(encoding="utf-8"))
    del latest["forecast_cycle"]["manifest_uri"]
    latest_path.write_text(json.dumps(latest), encoding="utf-8")
    object_root = Path(os.environ["OBJECT_STORE_ROOT"])
    assert list(object_root.rglob("forcing_version_record.json")), "the forcing witness must be present"
    store = LocalObjectStore(object_root, "s3://nhms")
    recorded_state_id = _init_state_id_for("2026-05-21T00:00:00Z", lead_hours=12)
    store.write_bytes_atomic(
        f"runs/{_STRICT_RUN_ID}/input/manifest.json",
        json.dumps({"initial_state": {"state_id": recorded_state_id, "quality": "warm_start"}}).encode("utf-8"),
    )
    if channel == "retry_downstream_after_raw_repair":
        store.write_bytes_atomic(_RAW_MANIFEST_KEY, b'{"source_id": "gfs"}')
    else:
        assert not (object_root / _RAW_MANIFEST_KEY).exists()
    _selected, candidates, blocked, skipped = _budget_pass(scheduler())
    assert skipped == []
    return candidates, blocked


def _assert_blocked_for_an_operator(evidence: Any, error_code: str) -> None:
    assert evidence["reason"] == "permanent_failure_guard"
    assert evidence["failure"]["reason_code"] == error_code
    assert evidence["retry_policy"]["automatic_retry_allowed"] is False
    assert evidence["retry_policy"]["manual_retry_required"] is True
    assert "restart_stage" not in evidence
    assert "raw_manifest_repair" not in evidence


@pytest.mark.parametrize("error_code", _REFRESH_RETRY_FORCING_INPUT_CODES)
@pytest.mark.parametrize("channel", _RAW_REPAIR_CHANNELS)
def test_strict_lane_raw_repair_never_retries_a_forcing_input_forecast_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channel: str, error_code: str
) -> None:
    """Re-ingesting raw input cannot repair a rejected forcing package (#2727).

    Pre-#2727 both channels answered before the permanent-failure guard and the strict
    upgrade rewrote the retry to a ``forecast`` restart: the after-repair channel
    re-staged the same package, the repair channel ran the full chain under evidence
    that said ``forecast``.
    """

    candidates, blocked = _raw_repair_pass(
        tmp_path, monkeypatch, channel=channel, rows=_strict_forecast_failure_rows(error_code)
    )

    assert [
        (
            item.state_evidence.get("reason"),
            item.state_evidence.get("raw_manifest_repair", {}).get("manifest_exists"),
            scheduler_module._candidate_restart_stage(item),
        )
        for item in candidates
    ] == []
    (item,) = blocked
    _assert_blocked_for_an_operator(item.state_evidence, error_code)


@pytest.mark.parametrize(
    ("failed_stage", "error_code"),
    [("forecast", "SHUD_FAILED"), ("state_save_qc", "STATE_SAVE_QC_TASK_FAILED")],
)
@pytest.mark.parametrize("channel", _RAW_REPAIR_CHANNELS)
def test_strict_lane_raw_repair_keeps_the_retry_of_every_other_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channel: str, failed_stage: str, error_code: str
) -> None:
    """Pin (#2727): a non-forcing-input forecast failure and a post-forecast failure keep the retry.

    The reason and the restart stage are not asserted: the strict warm-start upgrade
    may rewrite them (it is not touched by #2727).
    """

    rows = _strict_forecast_failure_rows(error_code) if failed_stage == "forecast" else _strict_rows(error_code)
    candidates, blocked = _raw_repair_pass(tmp_path, monkeypatch, channel=channel, rows=rows)

    assert blocked == []
    (candidate,) = candidates
    evidence = candidate.state_evidence
    assert evidence["failure"]["stage"] == failed_stage
    assert evidence["raw_manifest_repair"]["manifest_exists"] is (channel == "retry_downstream_after_raw_repair")
    assert evidence["retry_policy"]["automatic_retry_allowed"] is True


def _record_repair_download(tmp_path: Path, repository: FileOrchestrationJournalRepository, channel: str) -> None:
    """None lane: the succeeded source-cycle download (later than any failure) and the raw manifest."""

    repository.upsert_pipeline_job(
        {
            "run_id": f"cycle_gfs_{_CYCLE}",
            "cycle_id": _CYCLE_ID,
            "source_id": "gfs",
            "model_id": None,
            "job_id": f"job_cycle_gfs_{_CYCLE}_download_retry_1",
            "stage": "download",
            "job_type": "download_source_cycle",
            "status": "succeeded",
            "finished_at": "2099-01-01T00:00:00Z",
        }
    )
    if channel == "retry_downstream_after_raw_repair":
        LocalObjectStore(tmp_path / "object-store", "s3://nhms").write_bytes_atomic(
            f"raw/gfs/{_CYCLE}/manifest.json", b'{"source_id": "gfs"}'
        )


def _none_lane_raw_repair_decision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, channel: str, failed_stage: str, error_code: str
) -> Any:
    """None lane, the chain's own journal: ``failed_stage`` fails for good, then the raw-repair geometry."""

    (candidate,) = candidates = [_candidate(0)]
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    client = _Runtime(
        fail_stage=failed_stage,
        failures_before_success_by_stage={failed_stage: 1},
        array_results_by_stage={failed_stage: [["failed"]]},
        task_error_codes={(failed_stage, 0): error_code},
    )
    _run_pass(tmp_path, repository, client, _cohort_basins(candidates), max_retries=0)
    _plant_forcing_witness(tmp_path, monkeypatch, candidate)
    _record_repair_download(tmp_path, repository, channel)
    (decision,) = _decisions(repository, candidates)
    assert "strict_warm_start" not in decision.evidence
    return decision


@pytest.mark.parametrize("error_code", _REFRESH_RETRY_FORCING_INPUT_CODES)
@pytest.mark.parametrize("channel", _RAW_REPAIR_CHANNELS)
def test_none_lane_raw_repair_never_retries_a_forcing_input_forecast_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channel: str, error_code: str
) -> None:
    """Without the strict lane the retry was the full chain under the same run id (#2727).

    That retry adopts the succeeded convert / forcing rows and regenerates nothing, so
    the candidate is blocked for an operator here too.
    """

    decision = _none_lane_raw_repair_decision(
        tmp_path, monkeypatch, channel=channel, failed_stage="forecast", error_code=error_code
    )

    assert (decision.action, decision.reason) == ("blocked", "permanent_failure_guard")
    _assert_blocked_for_an_operator(decision.evidence, error_code)


@pytest.mark.parametrize(
    ("failed_stage", "error_code"),
    [("forecast", "SHUD_FAILED"), ("state_save_qc", "STATE_SAVE_QC_TASK_FAILED")],
)
@pytest.mark.parametrize("channel", _RAW_REPAIR_CHANNELS)
def test_none_lane_raw_repair_keeps_the_retry_of_every_other_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, channel: str, failed_stage: str, error_code: str
) -> None:
    """Pin (#2727): the raw-repair decision of every other failure is unchanged."""

    decision = _none_lane_raw_repair_decision(
        tmp_path, monkeypatch, channel=channel, failed_stage=failed_stage, error_code=error_code
    )

    assert (decision.action, decision.reason) == ("retry", channel)
    assert decision.evidence["stage"] == failed_stage
    assert decision.evidence["failure"]["reason_code"] == error_code
    assert decision.evidence["restart_stage"] is None
    assert decision.evidence["restart_from_stage"] == "download"
    assert decision.evidence["raw_manifest_repair"]["manifest_exists"] is (
        channel == "retry_downstream_after_raw_repair"
    )


# --- 5. after the restart: a second failure and an in-flight restart ------------------------


def _restart_pass_two(
    tmp_path: Path, member_count: int, *, error_code: str | None
) -> tuple[Any, Any, list[Any], list[Any]]:
    repository, client, candidates, master = _state_save_failure_pass(tmp_path, member_count, error_code=error_code)
    _mark(repository, master)
    decisions = _decisions(repository, candidates)
    assert {decision.evidence.get("restart_stage") for decision in decisions} == {"state_save_qc"}
    basins, _manifests = _pass_two_basins(candidates, decisions)
    return repository, client, candidates, basins


@pytest.mark.parametrize(
    ("member_count", "error_code"),
    [(1, None), (1, "STATE_SAVE_QC_TASK_FAILED"), (3, None)],
    ids=["single_transient", "single_non_transient", "cohort_transient"],
)
def test_restarted_state_save_qc_that_fails_again_is_not_a_second_manual_retry(
    tmp_path: Path, member_count: int, error_code: str | None
) -> None:
    """The consumed marker does not re-arm: the new failure meets the ordinary guards."""

    repository, client, candidates, basins = _restart_pass_two(tmp_path, member_count, error_code=error_code)
    client.failures_before_success_by_stage["state_save_qc"] = 99
    client.array_results_by_stage["state_save_qc"] = [["failed"] * member_count]
    if error_code:
        client.task_error_codes[("state_save_qc", 1)] = error_code
    before = len(client.submissions)
    _run_pass(tmp_path, repository, client, basins, max_retries=0)
    assert _new_stages(client, before) == ["state_save_qc"]

    for decision in _decisions(repository, candidates):
        assert (decision.action, decision.reason) == ("blocked", "permanent_failure_guard")
        assert decision.evidence["retry_policy"]["manual_retry_required"] is True
        assert decision.evidence["retry_policy"].get("manual_retry_marker") is not True
        for key in ("restart_stage", _ADDED):
            assert key not in decision.evidence, key


class _PassInterrupted(BaseException):
    """Ends the pass while the restart row is running: the next pass reads that journal."""


def test_running_model_less_restart_row_makes_the_next_pass_skip_active(tmp_path: Path) -> None:
    repository, client, candidates, basins = _restart_pass_two(tmp_path, 3, error_code=None)
    poll = client.get_job_status

    def interrupt_while_running(job_id: str) -> dict[str, Any]:
        status = poll(job_id)
        if status["stage"] == "state_save_qc" and client.poll_counts[job_id] >= 2:
            raise _PassInterrupted
        return status

    client.get_job_status = interrupt_while_running
    before = len(client.submissions)
    with pytest.raises(_PassInterrupted):
        _run_pass(tmp_path, repository, client, basins, max_retries=0)
    assert _new_stages(client, before) == ["state_save_qc"]
    running = [row for row in repository.query_pipeline_jobs_by_cycle(_CYCLE_ID) if row.get("status") == "running"]
    assert [(row.get("stage"), row.get("model_id")) for row in running] == [("state_save_qc", None)]

    for decision in _decisions(repository, candidates):
        assert (decision.action, decision.reason) == ("skip", "active_slurm_job")
        assert decision.evidence["decision"] == "skip_active"
        assert decision.evidence["replacement_submitted"] is False
