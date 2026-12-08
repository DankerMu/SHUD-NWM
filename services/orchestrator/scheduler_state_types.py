from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from packages.common import status_vocab as _vocab
from services.orchestrator.retry_identity import DEFAULT_RETRY_LIMIT  # noqa: F401

CANDIDATE_STATE_TASK_RESULT_LIMIT = 16
DEFAULT_CANDIDATE_STATE_JOB_LIMIT = 100
DEFAULT_CANDIDATE_STATE_EVENT_LIMIT = 100
STATE_M23_COMPARISON_FIELDS = (
    "basin_id",
    "basin_version_id",
    "river_network_version_id",
    "canonical_product_id",
    "forcing_version_id",
    "hydro_run_id",
    "published_manifest_id",
)
STATE_CANDIDATE_SCOPED_PROOF_FIELDS = (
    "run_id",
    "forcing_version_id",
    "hydro_run_id",
    "published_manifest_id",
)
STATE_STRONG_CANDIDATE_SCOPED_PROOF_FIELDS = STATE_CANDIDATE_SCOPED_PROOF_FIELDS
ACTIVE_PIPELINE_STATUSES = set(_vocab.ACTIVE_PIPELINE_STATUSES)
# THE single definition of "is this hydro run in flight?" — chain and
# file_orchestration_journal both bind this very object. #1581's "pending"-less copies are
# adjudicated away: "pending" is what manual retry writes once the retry job is submitted.
ACTIVE_HYDRO_STATUSES = set(_vocab.ACTIVE_HYDRO_STATUSES)
# Scheduler durable-success predicate: "is the pipeline durably done?". THE single definition —
# chain.COMPLETED_HYDRO_STATUSES, file_orchestration_journal.COMPLETED_HYDRO_STATUSES and
# scheduler_state_failure._durable_shud_output_exists all read this very object (#1581).
# Holds "complete" on top of the three members of the manual-retry refusal set in
# services/orchestrator/retry.py, which answers the different question "may an operator retry this
# run?" and is named distinctly on purpose (change durable-status-name-split — grep that name for
# both sides). Do not merge the two.
#
# "complete" is kept as the one member outside the hydro.run_status enum (#1581 design D5). Until
# R3 (#3260) deleted the SQL repository it was dead on the DB lane: hydro.run_status is a closed
# enum (db/migrations/000003_enums.sql plus the "pending" ADD VALUE in 000013) and that
# repository's has_completed_pipeline compared status::text, so the member could never match
# there. On the file-journal lane no production writer emits it, but
# _validate_hydro_run_identity constrains identity fields only and never the status, and the
# journal's test construction face writes hydro_status="complete" — so dropping it would change
# journal decisions there. tests/test_hydro_status_set_parity.py pins it as that single exception.
DURABLE_HYDRO_SUCCESS_STATUSES = set(_vocab.DURABLE_HYDRO_SUCCESS_STATUSES)
# The hydro_run statuses whose journal write CLEARS the row's error code -- it is NOT the
# durable-output success set above, which answers a different question. Consumed by
# file_orchestration_journal.update_hydro_run_status (the write at :2485 of 4f3fd89a) and, as
# scheduler_state_failure._HYDRO_RUN_CODE_CLEARING_STATUSES, by _downstream_recorded_error_code.
# Until R3 (#3260) deleted the SQL backend, its update_hydro_run_status only assigned when the
# incoming value was not None, so a successful transition there left an older code in place: a code
# sitting on a run row in one of these statuses was stale residue rather than the current failure's
# own record. Frozen because
# tests/test_production_scheduler.py pins the alias' top-level type.
HYDRO_RUN_CODE_CLEARING_STATUSES = _vocab.HYDRO_RUN_CODE_CLEARING_STATUSES
TERMINAL_PIPELINE_SUCCESS_STATUSES = set(_vocab.PIPELINE_JOB_SUCCESS)
TERMINAL_PIPELINE_COMPLETION_STAGES = {"parse", "state_save_qc", "publish"}
FAILED_PIPELINE_STATUSES = set(_vocab.FAILED_PIPELINE_STATUSES)
DOWNSTREAM_RESTART_STAGES = ("convert", "forcing", "forecast", "parse", "state_save_qc", "publish", "copyback")
DOWNSTREAM_STAGE_ALIASES = {
    "convert": "convert",
    "convert_canonical": "convert",
    "canonical": "convert",
    "forcing": "forcing",
    "produce_forcing": "forcing",
    "produce_forcing_array": "forcing",
    "forecast": "forecast",
    "run_shud_forecast": "forecast",
    "run_shud_forecast_array": "forecast",
    "parse": "parse",
    "parse_output": "parse",
    "parse_output_array": "parse",
    "state_save_qc": "state_save_qc",
    "save_state_snapshot": "state_save_qc",
    "save_state_snapshot_array": "state_save_qc",
    "publish": "publish",
    "publish_tiles": "publish",
    "copyback": "copyback",
    "run_tree_copyback": "copyback",
}
NATIVE_SHUD_STAGE_ALIASES = {"forecast", "run_shud_forecast", "forecast_run", "analysis_run"}


#: #2603: stages whose model-less cohort rows are attributed by recorded
#: membership.  ``forecast`` is absent: a forecast array master's per-member truth
#: is the per-model task projection rows (#2559), and attributing the master too
#: changes single-model decisions (must-preserve).  ``convert`` is present (#3574):
#: its model-less row records its members since #2546, and a shared cohort's
#: failed, cancelled or in-flight convert row must reach its member candidates
#: exactly as a one-model cohort's row (which names its model) does.  Attribution
#: does not make a convert success a completion: only
#: ``TERMINAL_PIPELINE_COMPLETION_STAGES`` complete a candidate.
COHORT_MEMBER_ATTRIBUTED_STAGES = frozenset({"convert", "forcing", *TERMINAL_PIPELINE_COMPLETION_STAGES})


def cohort_member_row_is_attributed(job: Mapping[str, Any]) -> bool:
    """#2603 B2/B3: a model-less cohort row that counts as the candidate's own.

    Reads the file journal's ``cohort_membership == "member"`` annotation (never
    recomputes it) and gates it to ``COHORT_MEMBER_ATTRIBUTED_STAGES``.  A member
    row that ended partially without determinable per-task outcomes
    (``cohort_task_outcome == "unknown"``) is attributed to no member.
    """

    if job.get("cohort_membership") != "member" or job.get("model_id") not in (None, ""):
        return False
    if job.get("cohort_task_outcome") == "unknown":
        return False
    stage = DOWNSTREAM_STAGE_ALIASES.get(str(job.get("stage") or job.get("job_type") or ""))
    return stage in COHORT_MEMBER_ATTRIBUTED_STAGES


TRANSIENT_RETRY_REASON_CODES = {
    "SLURM_TIMEOUT",
    "SLURM_JOB_TIMEOUT",
    "SLURM_DEADLINE",
    "NODE_FAILURE",
    "PREEMPTED",
    "STORAGE_WRITE_FAILED",
    "SBATCH_SUBMISSION_FAILED",
    "SLURM_UNAVAILABLE",
    "SLURM_RESERVATION_LOST",
    "SOURCE_CYCLE_UNAVAILABLE",
    "SOURCE_UNAVAILABLE",
    "ADAPTER_UNAVAILABLE",
    "STATE_SAVE_SUBMIT_AMBIGUOUS",
}


class SchedulerCandidateLike(Protocol):
    candidate_id: str
    source_id: str
    cycle_id: str
    cycle_time_utc: datetime
    model_id: str
    basin_id: str
    basin_version_id: str | None
    river_network_version_id: str | None
    resource_profile: Mapping[str, Any]
    run_id: str
    forcing_version_id: str

@dataclass(frozen=True)
class CandidateStateDecision:
    action: str
    reason: str | None
    evidence: Mapping[str, Any] = field(default_factory=dict)
