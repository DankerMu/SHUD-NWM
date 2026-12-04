"""The two invariants a resumed array row's task mapping rests on (#3522).

A resumed array row maps its per-task results onto this pass's basins by task id, and a
cohort's task id is the basin's position (``_normalize_cycle_basins``).  The #3507 reorder
restores the recorded order only when the row's recorded members are exactly this pass's
basins; otherwise ``resume_cycle_stage`` keeps this pass's order.  That is safe because:

1. **Order.** The basins of one execution cohort reach ``orchestrate_cycle`` in ascending
   ``model_id`` order, whatever order the registry returns its rows in (the sort in
   ``scheduler_models.discover_models``; later steps keep it, except that a predecessor
   backfill candidate is put first, a same-set reorder the #3507 restore covers).
2. **Split.** A downstream array row (``parse`` / ``state_save_qc``) is read only under its
   cohort run id, which hashes the member set and the restart stage.  Once such a row ends
   partially, each member's candidate state follows its own task
   (``file_journal_candidates._cohort_member_row_view``), so on the next pass the member
   whose task succeeded and the members whose task failed land in different cohorts under
   new run ids, and none of them reads the original row or a nested subset retry row.

Residual (not handled, recorded in the comment at the ``partially_failed`` branch of
``resume_cycle_stage``): a subset retry row is selected by a full-member pass only when
the per-task outcome events of both the original and the retry row are unreadable.

Seams: the real ``ProductionScheduler.run_once`` over a registry double (order); the real
``orchestrate_cycle`` stage loop against a real ``FileOrchestrationJournalRepository``,
then the real ``candidate_state`` read, ``_candidate_state_decision``, restart cohorting,
cohort run id and ``find_existing_stage_job`` (split).  Only the Slurm runtime, the
registry and the scheduler's orchestrator (order test) are doubles.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from services.orchestrator import scheduler as scheduler_module
from services.orchestrator.chain import CycleOrchestrationContext
from services.orchestrator.chain_runtime_utils import _cycle_orchestration_run_id, _restart_stage_from_basins
from services.orchestrator.chain_stages import COMPUTE_STATE_SAVE_QC_TERMINAL_STAGE
from services.orchestrator.file_orchestration_journal import (
    FileJournalRetryService,
    FileOrchestrationJournalRepository,
)
from services.orchestrator.retry import RetryConfig
from services.orchestrator.retry_identity import DEFAULT_RETRY_LIMIT
from services.orchestrator.scheduler import ProductionScheduler
from tests.test_cohort_membership_attribution import (
    _CYCLE,
    _CYCLE_ID,
    _CYCLE_TIME,
    _candidate,
    _cohort_basins,
    _decision,
    _Runtime,
    _state,
)
from tests.test_orchestration_chain import _orchestrator
from tests.test_production_scheduler import (
    FakeAdapter,
    FakeCandidateStateRepository,
    FakeForcingProducer,
    FakeProductionOrchestrator,
    FakeRegistry,
    _db_free_journal_stand_in,
    _db_free_pass_config,
    _dt,
    _fresh_zero_row_readiness_provider,
    _model,
    _raw_ready_state,
)

# --- 1. order: registry row order does not reach the task ids -----------------------------


def test_cohort_basins_follow_model_id_order_whatever_the_registry_row_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cycle_time = _dt("2026-05-21T06:00:00Z")
    policy = {"source": "gfs", "forecast_hours": [0, 3]}
    source_object = {"source": "gfs", "manifest_object_key": "raw/gfs/2026052106/manifest.json"}
    orchestrator = FakeProductionOrchestrator()
    # Neither ascending nor descending; one restart cohort, no resource-profile override.
    registry_rows = [_model(f"model_{name}", f"basin_{name}") for name in ("c", "a", "d", "b")]
    scheduler = ProductionScheduler(
        _db_free_pass_config(monkeypatch, tmp_path, now=_dt("2026-05-21T12:00:00Z"), dry_run=False),
        registry=FakeRegistry(registry_rows),
        adapters={
            "gfs": FakeAdapter(
                "gfs",
                [("2026-05-21T06:00:00Z", True)],
                policy_identity=policy,
                source_object_identity=source_object,
            )
        },
        active_repository=_db_free_journal_stand_in(FakeCandidateStateRepository(_raw_ready_state(cycle_time))),
        canonical_readiness_provider=_fresh_zero_row_readiness_provider(
            cycle_time, policy=policy, source_object=source_object
        ),
        forcing_producer=FakeForcingProducer(),
        orchestrator_factory=lambda _source_id: orchestrator,
    )

    result = scheduler.run_once()

    expected = ["model_a", "model_b", "model_c", "model_d"]
    assert result.status == "submitted"
    # One (source, cycle) group, one restart cohort, one execution cohort.
    assert len(orchestrator.calls) == 1
    basins = orchestrator.calls[0]["basins"]
    assert len({basin["orchestration_run_id"] for basin in basins}) == 1
    assert [basin["model_id"] for basin in basins] == expected
    assert [candidate["model_id"] for candidate in result.evidence["candidates"]] == expected
    assert [model["model_id"] for model in result.evidence["model_discovery"]["models"]] == expected
    # The real orchestrator numbers the tasks by position in exactly this list.
    real = _orchestrator(tmp_path / "orchestrator", FileOrchestrationJournalRepository(tmp_path / "journal"), None)
    normalized = real._normalize_cycle_basins([dict(basin) for basin in basins], "gfs", cycle_time)
    assert [(entry["task_id"], entry["model_id"]) for entry in normalized] == list(enumerate(expected))


# --- 2. split: a partially ended downstream row moves its members to new run ids --------

_TERMINAL_STAGE = {"parse": "parse", "state_save_qc": COMPUTE_STATE_SAVE_QC_TERMINAL_STAGE}
# Per Slurm attempt of the stage, across both passes: pass 0's row fails every task; pass 1's
# row ends S,F,F; a nested retry (when granted) runs the two failed tasks and ends S,F; a
# second nested retry (when granted) runs the last failed task and fails it again.
_STAGE_ATTEMPTS = [
    ["failed", "failed", "failed"],
    ["succeeded", "failed", "failed"],
    ["succeeded", "failed"],
    ["failed"],
]
# variant -> (pass 1's retry budget, the subset retry row's status or None when none is
# written, the stage row the writing pass's run id + full member set would select: job id
# suffix and its recorded members).
_VARIANTS = {
    "single_row": (None, None, ("", ["model_0", "model_1", "model_2"])),
    "subset_retry_exhausted": (1, "permanently_failed", ("_retry_1", ["model_1", "model_2"])),
    "subset_retry_then_retried": (2, "partially_failed", ("_retry_1_retry_2", ["model_2"])),
}
# (stage, variant) -> the next pass: {restart stage: members} and the members it skips.
_NEXT_PASS = {
    ("parse", "single_row"): ({"parse": ["model_1", "model_2"], "state_save_qc": ["model_0"]}, []),
    ("parse", "subset_retry_exhausted"): ({"parse": ["model_2"], "state_save_qc": ["model_0", "model_1"]}, []),
    ("parse", "subset_retry_then_retried"): ({"parse": ["model_2"], "state_save_qc": ["model_0", "model_1"]}, []),
    ("state_save_qc", "single_row"): ({"state_save_qc": ["model_1", "model_2"]}, ["model_0"]),
    ("state_save_qc", "subset_retry_exhausted"): ({"state_save_qc": ["model_2"]}, ["model_0", "model_1"]),
    ("state_save_qc", "subset_retry_then_retried"): ({"state_save_qc": ["model_2"]}, ["model_0", "model_1"]),
}


def _execution_cohorts(
    repository: FileOrchestrationJournalRepository, candidates: Sequence[Any]
) -> tuple[list[tuple[str, list[Any], str]], dict[str, Any]]:
    """The scheduler's own cohorting of a pass, from the journal's candidate state.

    Returns ``(restart stage, member candidates, cohort run id)`` per execution cohort and
    the decision per model.  The retry limit is the scheduler default (``DEFAULT_RETRY_LIMIT``,
    which ``NHMS_SCHEDULER_RETRY_LIMIT`` falls back to), so this is the production decision; at
    a limit of 1 the failed members would be blocked by ``permanent_failure_guard`` and the
    next pass would carry no cohort at all.
    """

    decisions = {
        candidate.model_id: _decision(repository, candidate, retry_limit=DEFAULT_RETRY_LIMIT)
        for candidate in candidates
    }
    selected = [
        scheduler_module._candidate_with_state_evidence(candidate, decisions[candidate.model_id].evidence)
        for candidate in candidates
        if decisions[candidate.model_id].action == "retry"
    ]
    cohorts = []
    for cohort_key, members in scheduler_module._restart_compatible_candidate_cohorts(selected):
        for execution, run_id in scheduler_module._candidate_execution_cohorts("gfs", _CYCLE_TIME, cohort_key, members):
            cohorts.append((cohort_key[1], execution, run_id))
    return cohorts, decisions


def _pass(
    tmp_path: Path,
    repository: FileOrchestrationJournalRepository,
    client: _Runtime,
    stage: str,
    basins: list[dict[str, Any]],
    *,
    max_retries: int | None,
) -> Any:
    retry_service = (
        None
        if max_retries is None
        else FileJournalRetryService(repository, RetryConfig(max_retries=max_retries, backoff_schedule=[0]))
    )
    orchestrator = _orchestrator(
        tmp_path, repository, client, terminal_stage=_TERMINAL_STAGE[stage], retry_service=retry_service
    )
    return orchestrator.orchestrate_cycle("gfs", _CYCLE, basins)


def _existing_stage_row(
    tmp_path: Path,
    repository: FileOrchestrationJournalRepository,
    stage: str,
    basins: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """The row ``find_existing_stage_job`` hands the stage loop of a pass over ``basins``."""

    orchestrator = _orchestrator(tmp_path, repository, _Runtime(), terminal_stage=_TERMINAL_STAGE[stage])
    normalized = orchestrator._normalize_cycle_basins(basins, "gfs", _CYCLE_TIME)
    context = CycleOrchestrationContext(
        source_id="gfs",
        cycle_time=_CYCLE_TIME,
        cycle_id=_CYCLE_ID,
        run_id=_cycle_orchestration_run_id("gfs", _CYCLE_TIME, normalized),
        all_basins=normalized,
        active_basins=list(normalized),
        restart_stage=_restart_stage_from_basins(normalized),
    )
    definition = next(definition for definition in orchestrator.stages if definition.stage == stage)
    jobs = orchestrator._query_pipeline_jobs_for_cycle_context(context)
    return orchestrator._find_existing_stage_job(jobs, definition, context=context)


def _stage_rows(repository: FileOrchestrationJournalRepository, stage: str) -> dict[str, dict[str, Any]]:
    reader = FileOrchestrationJournalRepository(repository.root)
    return {row["job_id"]: row for row in reader.query_pipeline_jobs_by_cycle(_CYCLE_ID) if row["stage"] == stage}


def _own_task_outcomes(
    repository: FileOrchestrationJournalRepository, candidate: Any, job_ids: Sequence[str]
) -> dict[str, Any]:
    return {
        job["job_id"]: job.get("cohort_task_outcome")
        for job in _state(repository, candidate, retry_limit=DEFAULT_RETRY_LIMIT)["pipeline_jobs"]
        if job["job_id"] in job_ids
    }


@pytest.mark.parametrize("variant", list(_VARIANTS))
@pytest.mark.parametrize("stage", ["parse", "state_save_qc"])
def test_partially_ended_downstream_row_splits_its_members_under_new_run_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stage: str, variant: str
) -> None:
    if stage == "state_save_qc":
        monkeypatch.setenv("NHMS_ORCHESTRATOR_TERMINAL_STAGE", COMPUTE_STATE_SAVE_QC_TERMINAL_STAGE)
    else:
        monkeypatch.delenv("NHMS_ORCHESTRATOR_TERMINAL_STAGE", raising=False)
    max_retries, subset_status, control = _VARIANTS[variant]
    candidates = [_candidate(index) for index in range(3)]
    repository = FileOrchestrationJournalRepository(tmp_path / "journal")
    client = _Runtime(fail_stage=stage, array_results_by_stage={stage: _STAGE_ATTEMPTS})

    # Pass 0: the full cohort's forecast succeeds and every task of the stage fails.
    first = _pass(tmp_path / "pass-0", repository, client, stage, _cohort_basins(candidates), max_retries=None)
    assert [(result.stage, result.status) for result in first.stages] == [("forecast", "succeeded"), (stage, "failed")]

    # Pass 1: the scheduler restarts the whole cohort at the stage (a downstream-restart
    # cohort of the full member set, the shape the residual case needs).
    (only,), decisions = _execution_cohorts(repository, candidates)
    restart_stage, members, written_run_id = only
    assert (restart_stage, [member.model_id for member in members]) == (stage, ["model_0", "model_1", "model_2"])
    evidence = {model_id: dict(decision.evidence) for model_id, decision in decisions.items()}
    pass_one_basins = _cohort_basins(members, restart_stage=stage, evidence=evidence)
    assert {basin["orchestration_run_id"] for basin in pass_one_basins} == {written_run_id}
    second = _pass(tmp_path / "pass-1", repository, client, stage, pass_one_basins, max_retries=max_retries)
    assert [(result.stage, result.status) for result in second.stages] == [(stage, "partially_failed")]

    original_id = f"job_{written_run_id}_{stage}"
    subset_id = f"{original_id}_retry_1"
    rows = _stage_rows(repository, stage)
    original = rows[original_id]
    assert (original["run_id"], original["status"]) == (written_run_id, "partially_failed")
    assert [member["model_id"] for member in original["cohort_members"]] == ["model_0", "model_1", "model_2"]
    if subset_status is None:
        assert subset_id not in rows
        outcome_rows = {original_id: ["succeeded", "failed", "failed"]}
    else:
        subset = rows[subset_id]
        assert (subset["run_id"], subset["status"]) == (written_run_id, subset_status)
        # Re-indexed: the subset's task 0 is model_1, task 1 is model_2.
        assert [(member["array_task_id"], member["model_id"]) for member in subset["cohort_members"]] == [
            (0, "model_1"),
            (1, "model_2"),
        ]
        outcome_rows = {original_id: ["succeeded", "failed", "failed"], subset_id: [None, "succeeded", "failed"]}
        if max_retries == 2:
            # The second nested retry ran model_2 alone and failed it with the budget spent.
            last = rows[f"{subset_id}_retry_2"]
            assert (last["status"], [member["model_id"] for member in last["cohort_members"]]) == (
                "permanently_failed",
                ["model_2"],
            )
    # Each member's view of the partially ended rows follows its own task (never ``unknown``).
    for index, candidate in enumerate(candidates):
        expected_outcomes = {
            job_id: outcomes[index] for job_id, outcomes in outcome_rows.items() if outcomes[index] is not None
        }
        assert _own_task_outcomes(repository, candidate, list(outcome_rows)) == expected_outcomes

    # The next pass, cohorted by the scheduler from the journal.
    cohorts, decisions = _execution_cohorts(repository, candidates)
    expected_cohorts, expected_skipped = _NEXT_PASS[(stage, variant)]
    assert {restart: [member.model_id for member in members] for restart, members, _ in cohorts} == expected_cohorts
    assert sorted(model_id for model_id, decision in decisions.items() if decision.action == "skip") == expected_skipped
    succeeded = {"model_0"} if subset_status is None else {"model_0", "model_1"}
    for _restart, members, run_id in cohorts:
        member_ids = {member.model_id for member in members}
        # The members whose own task succeeded never share a cohort with those whose task failed.
        assert member_ids <= succeeded or not member_ids & succeeded
        # No cohort reuses the run id the rows were written under ...
        assert run_id != written_run_id
    # ... so no next-pass cohort finds any of those rows for the stage (rows are read by run id).
    next_evidence = {model_id: dict(decision.evidence) for model_id, decision in decisions.items()}
    for restart, members, run_id in cohorts:
        basins = _cohort_basins(members, restart_stage=restart, evidence=next_evidence)
        assert {basin["orchestration_run_id"] for basin in basins} == {run_id}
        assert _existing_stage_row(tmp_path / f"next-{restart}", repository, stage, basins) is None

    # Positive control: a pass with the writing pass's run id and full member set does find a
    # row -- the latest retry row when one exists, whose members are not the pass's basins.
    control_suffix, control_members = control
    found = _existing_stage_row(tmp_path / "control", repository, stage, pass_one_basins)
    assert found is not None
    assert (found["job_id"], found["run_id"]) == (f"{original_id}{control_suffix}", written_run_id)
    assert [member["model_id"] for member in found["cohort_members"]] == control_members
