from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from services.orchestrator import chain as _chain
from services.orchestrator.accepted_submit_identity import (
    ACCEPTED_SUBMIT_CONTRACT_VERSION,
    BUDGET_REENTRY_PROVENANCE_FIELD,
    IDENTITY_MISMATCH_RELEASED_DECISION,
    INIT_STATE_IDENTITY_FIELD,
    MISSING_OUTPUT_RECOMPUTE_PROVENANCE_FIELD,
    QUARANTINE_RERUN_PROVENANCE_FIELD,
    accepted_submit_contract_is_current,
    accepted_submit_pipeline_job_model_id,
    accepted_submit_row_kind,
    canonical_budget_reentry_model_ids,
    canonical_forecast_cohort_init_state_identities,
    canonical_forecast_cohort_members,
    canonical_missing_output_recompute_model_ids,
    canonical_quarantine_rerun_model_ids,
    forecast_cohort_digest,
    forecast_cohort_identity_is_valid,
)
from services.orchestrator.accepted_submit_identity import (
    OPERATOR_VERIFIED_ABSENCE_DECISION as _OPERATOR_VERIFIED_ABSENCE_DECISION,
)
from services.orchestrator.chain_forced_resubmit import (
    _FORCE_TERMINAL_RESUBMIT_DECISIONS as _FORCE_TERMINAL_RESUBMIT_DECISIONS,
)
from services.orchestrator.chain_forced_resubmit import (
    _STAGE_ORDER as _STAGE_ORDER,
)

#: #1199 forced-resubmit evaluator/evidence ownership lives in
#: ``chain_forced_resubmit``.  This module retains the pre-existing
#: ``_FORCE_TERMINAL_RESUBMIT_DECISIONS``, ``_canonical_stage``, and
#: ``_terminal_stage_needs_forced_resubmit`` import/monkeypatch surface as
#: direct aliases so the class gate and historical callers/tests keep reading
#: exactly the same objects (one source of truth, no second implementation).
from services.orchestrator.chain_forced_resubmit import (
    FORCED_RESUBMIT_VETO_CAUSE_DECISION_NOT_IN_WHITELIST as FORCED_RESUBMIT_VETO_CAUSE_DECISION_NOT_IN_WHITELIST,
)
from services.orchestrator.chain_forced_resubmit import (
    FORCED_RESUBMIT_VETO_CAUSE_RESTART_STAGE_UNAVAILABLE as FORCED_RESUBMIT_VETO_CAUSE_RESTART_STAGE_UNAVAILABLE,
)
from services.orchestrator.chain_forced_resubmit import (
    FORCED_RESUBMIT_VETO_CAUSE_STAGE_BEFORE_RESTART as FORCED_RESUBMIT_VETO_CAUSE_STAGE_BEFORE_RESTART,
)
from services.orchestrator.chain_forced_resubmit import (
    FORCED_RESUBMIT_VETO_CAUSE_STATE_EVIDENCE_MISSING as FORCED_RESUBMIT_VETO_CAUSE_STATE_EVIDENCE_MISSING,
)
from services.orchestrator.chain_forced_resubmit import (
    FORCED_RESUBMIT_VETO_REASON as FORCED_RESUBMIT_VETO_REASON,
)
from services.orchestrator.chain_forced_resubmit import (
    FORCED_RESUBMIT_VETO_SCHEMA as FORCED_RESUBMIT_VETO_SCHEMA,
)
from services.orchestrator.chain_forced_resubmit import (
    FORCED_RESUBMIT_VETO_TEXT_FIELD_MAX as FORCED_RESUBMIT_VETO_TEXT_FIELD_MAX,
)
from services.orchestrator.chain_forced_resubmit import (
    _basin_qualifies_forced_resubmit as _basin_qualifies_forced_resubmit,
)
from services.orchestrator.chain_forced_resubmit import (
    _bounded_veto_text as _bounded_veto_text,
)
from services.orchestrator.chain_forced_resubmit import (
    _canonical_stage as _canonical_stage,
)
from services.orchestrator.chain_forced_resubmit import (
    _forced_resubmit_veto_record as _forced_resubmit_veto_record,
)
from services.orchestrator.chain_forced_resubmit import (
    _terminal_stage_needs_forced_resubmit as _terminal_stage_needs_forced_resubmit,
)
from services.orchestrator.file_orchestration_journal import (
    OPERATOR_RECOVERY_ATTESTATION_FIELD,
    FileJournalRetryService,
    FileOrchestrationJournalError,
)
from services.orchestrator.forcing_submit_identity import (
    canonical_forcing_cohort_members,
    forcing_attempt_comment_for,
    forcing_member_identity_is_complete,
    is_forcing_array_stage,
)
from services.orchestrator.retry_identity import (
    MANUAL_RETRYABLE_STATUSES,
    RETRY_ATTEMPT_FLOORS_FIELD,
    UPSTREAM_REFRESH_RETRYABLE_STATUSES,
    cohort_retry_attempt_floors,
    inline_retry_attempt,
    reservation_submission_attempt,
    retry_job_id,
    split_retry_job_identity,
)
from services.orchestrator.scheduler_state_types import DOWNSTREAM_STAGE_ALIASES

#: Canonical stages whose model-less cohort rows record their ``cohort_members``
#: at reservation without an accepted-submit master marker: the stages after
#: forecast (#2603 B4) and ``convert`` (#2546), so a sibling execution cohort's
#: active convert row is excluded from ``has_active_pipeline`` by its own list.
_MEMBER_RECORDING_DOWNSTREAM_STAGES = frozenset({"convert", "parse", "state_save_qc", "publish"})


class ForecastOrchestratorCycleMixin:
    def __init__(
        self,
        *,
        config: _chain.OrchestratorConfig,
        repository: _chain.OrchestratorRepository,
        state_manager: _chain.StateManager | None = None,
        slurm_client: _chain.SlurmGatewayClient | None = None,
        object_store: _chain.LocalObjectStore | None = None,
        retry_service: FileJournalRetryService | None = None,
    ) -> None:
        self.config = config
        self.repository = repository
        self.state_manager = state_manager
        self.slurm_client = slurm_client or _chain.HttpSlurmGatewayClient(
            config.slurm_gateway_url, timeout=config.slurm_gateway_timeout_seconds
        )
        self.object_store = object_store or _chain.LocalObjectStore(
            config.object_store_root, config.object_store_prefix
        )
        self.retry_service = retry_service
        self.retry_config = getattr(retry_service, "config", None) or _chain.RetryConfig()
        if config.terminal_stage is not None:
            self.stages = _chain.stages_through(self.stages, config.terminal_stage)
            self.final_pipeline_status = "succeeded"
        self._active_cycles: set[str] = set()
        self.duplicate_submission_skips: list[dict[str, _chain.Any]] = []

    def orchestrate_cycle(
        self,
        source: str,
        cycle_time: str | _chain.datetime,
        basins: _chain.Sequence[_chain.Mapping[str, _chain.Any] | _chain.ModelContext],
    ) -> _chain.PipelineResult:
        return _chain.chain_forecast_control.orchestrate_cycle(self, source, cycle_time, basins)

    def sync_cycle_statuses(self, cycle_id: str) -> list[dict[str, _chain.Any]]:
        return _chain.chain_forecast_control.sync_cycle_statuses(self, cycle_id)

    def cancel_active_cycle_jobs(
        self, cycle_id: str, *, reason: str = "operator_requested"
    ) -> list[dict[str, _chain.Any]]:
        return _chain.chain_forecast_control.cancel_active_cycle_jobs(self, cycle_id, reason=reason)

    def _log_uri_for_pipeline_job(self, job: _chain.Mapping[str, _chain.Any]) -> str | None:
        return _chain.chain_workspace.log_uri_for_pipeline_job(
            self,
            job,
            source_id_from_cycle_id=_chain._source_id_from_cycle_id,
            cycle_time_from_cycle_id=_chain._cycle_time_from_cycle_id,
        )

    def _display_log_publication_for_stage(
        self,
        *,
        source_id: str,
        cycle_time: _chain.datetime | None,
        run_id: str,
        job_id: str,
        stage: str,
        existing_log_uri: str | None = None,
    ) -> _chain.DisplayLogPublication:
        return _chain.chain_workspace.display_log_publication_for_stage(
            self,
            source_id=source_id,
            cycle_time=cycle_time,
            run_id=run_id,
            job_id=job_id,
            stage=stage,
            existing_log_uri=existing_log_uri,
        )

    def _display_log_publication_for_pipeline_job(
        self, job: _chain.Mapping[str, _chain.Any]
    ) -> _chain.DisplayLogPublication | None:
        return _chain.chain_workspace.display_log_publication_for_pipeline_job(self, job)

    def _try_publish_log_for_advertise(
        self, slurm_job_id: str, publication: _chain.DisplayLogPublication
    ) -> _chain.DisplayLogPublicationAttempt:
        return _chain.chain_workspace.try_publish_log_for_advertise(self, slurm_job_id, publication)

    @staticmethod
    def _log_persistence_error(candidate_uri: str, error: Exception) -> _chain.OrchestratorError:
        return _chain.chain_workspace.log_persistence_error(candidate_uri, error)

    @staticmethod
    def _raise_publish_error_after_durable_update(attempt: _chain.DisplayLogPublicationAttempt | None) -> None:
        return _chain.chain_workspace.raise_publish_error_after_durable_update(attempt)

    def _run_cycle_chain(self, context: _chain.CycleOrchestrationContext) -> _chain.PipelineResult:
        from services.orchestrator import chain_forecast_execution

        return chain_forecast_execution._run_cycle_chain(self, context)

    def _retry_cycle_stage_job_id(
        self,
        context: _chain.CycleOrchestrationContext,
        stage: _chain.StageDefinition,
        existing_jobs: _chain.Sequence[_chain.Mapping[str, _chain.Any]],
    ) -> str:
        # ``context.retry_attempt`` here is the invocation claim only (#2393): the
        # stage loop resets it at every stage entry, so another stage's
        # reservation attempt never short-circuits this stage's own derivation.
        base_job_id = _chain._pipeline_job_id(context.run_id, stage.stage)
        attempt = context.retry_attempt or _chain._next_retry_attempt_for_stage(
            existing_jobs, base_job_id=base_job_id, stage=stage
        )
        if attempt <= 0:
            attempt = 1
        return _chain._pipeline_retry_job_id(base_job_id, attempt)

    @staticmethod
    def _terminal_stage_needs_manual_retry(
        context: _chain.CycleOrchestrationContext, job: _chain.Mapping[str, _chain.Any]
    ) -> bool:
        if str(job.get("status") or "") == "reservation_lost" and job.get("slurm_job_id") in (None, ""):
            # #1748: ADDITIVE disjunct.  The reconcile-verified retry predicate
            # below legitimately accepts exactly two absence decisions --
            # ``absence_retry_permitted`` and the typed-demotion-only
            # ``operator_verified_absence`` -- while the released-row attestation
            # is additive here at this consuming call site and never enters that
            # lower-level predicate.  Without this arm the released
            # identity-blocked shape returns the door verdict unconditionally,
            # which is why nothing -- not even
            # ``_terminal_stage_needs_forced_resubmit`` below -- could ever reach
            # a released row.
            return _verified_accepted_submit_forecast_retry(job) or _operator_recovery_attested(job)
        if _terminal_stage_needs_forced_resubmit(context, job):
            return True
        if context.retry_attempt is None:
            return False
        status = str(job.get("status") or "")
        return status in MANUAL_RETRYABLE_STATUSES

    @staticmethod
    def _terminal_stage_can_retry_after_upstream_refresh(
        job: _chain.Mapping[str, _chain.Any], *, refreshed_upstream_finished_at: _chain.datetime | None
    ) -> bool:
        if refreshed_upstream_finished_at is None:
            return False
        status = str(job.get("status") or "")
        if status not in UPSTREAM_REFRESH_RETRYABLE_STATUSES:
            return False
        terminal_time = _chain._pipeline_job_terminal_time(job)
        return terminal_time is None or terminal_time <= refreshed_upstream_finished_at

    def _schedule_cycle_stage_retry(
        self,
        result: _chain.StageRunResult,
        failure_number: int,
        *,
        attempt_floor: int | None = None,
    ) -> str | None:
        # ``attempt_floor``: the next free ``_retry_N`` of this stage's base id in
        # the snapshot that selected the failed row (#1845 x nested partial
        # retry).  Never re-read here: concurrent passes on one snapshot must
        # derive one replacement id.
        if self.retry_service is None:
            return None
        job = self._retry_job_for_stage_result(result, attempt_floor=attempt_floor)
        if job is None:
            return None
        retry_count = int(getattr(job, "retry_count", 0) or 0)
        backoff_seconds = _chain.compute_backoff_seconds(retry_count, self.retry_config.backoff_schedule)
        get_pipeline_job = getattr(self.repository, "get_pipeline_job", None)
        current = get_pipeline_job(result.pipeline_job_id) if callable(get_pipeline_job) else None
        if (
            isinstance(current, _chain.Mapping)
            and accepted_submit_contract_is_current(current)
            and accepted_submit_row_kind(current) == "master"
        ):
            should_retry = getattr(self.retry_service, "should_auto_retry", None)
            if callable(should_retry) and not bool(should_retry(job)):
                # Declining auto retry owns the permanent-failure mark (#1312).
                # Gate on the SERVICE SHAPE, not on the method name: a
                # retry service with no ``repository`` (the tests' store-less
                # db-free gate fake) carries the same method but no
                # persistence, and must keep returning None without marking
                # and without raising.
                if getattr(self.retry_service, "repository", None) is not None:
                    self._mark_declined_master_permanently_failed(job, current)
                return None
            # The next call to _submit_and_wait_cycle_stage owns creation of a
            # clean, versioned reservation using the then-current basin cohort.
            # Do not let the legacy retry adapter clone a marker-free row.
            base_job_id, suffix_attempt = split_retry_job_identity(result.pipeline_job_id)
            next_attempt = inline_retry_attempt(retry_count, suffix_attempt, failure_number)
            next_job_id = retry_job_id(base_job_id, next_attempt)
            _chain.time.sleep(backoff_seconds)
            return next_job_id
        handled = self.retry_service.handle_failed_job(job)
        handled_status = str(getattr(handled, "status", ""))
        handled_job_id = str(getattr(handled, "job_id"))
        self._release_retry_store_transaction()
        if handled_status != "pending":
            return None
        _chain.time.sleep(backoff_seconds)
        return handled_job_id

    def _mark_declined_master_permanently_failed(
        self,
        job: _chain.Any,
        current: _chain.Mapping[str, _chain.Any],
    ) -> None:
        """Land the decline's permanent-failure mark without owning the cycle.

        The mark (#1312) is two new journal records on a decline path that used
        to be write-free, and nothing between here and
        ``chain_forecast_execution`` (:219/:547) handles a journal write
        failure: letting one escape would replace the correct
        ``PipelineResult("failed")`` outcome with a pass-level
        ``production_orchestration_failed``.  The mark is idempotent, so the
        next pass re-lands it; only the journal's own failure classes are
        caught here, and the miss is recorded as durable operator evidence
        rather than swallowed.
        """

        try:
            self.retry_service.mark_permanently_failed(job)
        except (_chain.OrchestratorError, FileOrchestrationJournalError) as error:
            self._record_permanent_failure_mark_failure(current, error)

    def _record_permanent_failure_mark_failure(
        self,
        current: _chain.Mapping[str, _chain.Any],
        error: Exception,
    ) -> None:
        """Emit operator-visible evidence that a decline could not be marked."""

        insert_pipeline_event = getattr(self.repository, "insert_pipeline_event", None)
        if not callable(insert_pipeline_event):
            return
        job_id = str(current.get("job_id") or "")
        status = str(current.get("status") or "") or None
        reason = str(
            getattr(error, "error_code", None) or getattr(error, "reason", None) or type(error).__name__
        )
        try:
            insert_pipeline_event(
                entity_type="pipeline_job",
                entity_id=job_id,
                event_type="permanent_failure_mark_failed",
                status_from=status,
                status_to=status,
                message=(
                    "automatic retry declined but the permanent-failure mark could not be "
                    f"written (reason={reason}); the row stays at status={status}."
                ),
                details=_chain._safe_pipeline_event_details(
                    {
                        "pipeline_job_id": job_id,
                        "reason": reason,
                        "error_type": type(error).__name__,
                        "field": getattr(error, "field", None),
                        "retry_mark_pending": True,
                    }
                ),
            )
        except (_chain.OrchestratorError, FileOrchestrationJournalError):
            # Evidence emission must never abort a correct decline decision.
            pass

    def _release_retry_store_transaction(self) -> None:
        service = self.retry_service
        if service is None:
            return
        session = getattr(getattr(service, "store", None), "session", None)
        if session is None:
            return
        in_transaction = getattr(session, "in_transaction", None)
        if callable(in_transaction):
            if in_transaction():
                session.commit()
            return
        commit = getattr(session, "commit", None)
        if callable(commit):
            commit()

    def _retry_job_for_stage_result(
        self, result: _chain.StageRunResult, *, attempt_floor: int | None = None
    ) -> _chain.PipelineJob | None:
        from services.orchestrator import chain_forecast_execution

        return chain_forecast_execution._retry_job_for_stage_result(self, result, attempt_floor=attempt_floor)

    def _retry_partial_array_stage(
        self,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        result: _chain.StageRunResult,
        aggregation: _chain.ArrayAggregation,
        had_partial_before_stage: bool,
        last_partial_before_stage: str | None,
        confirmed_master: Any = None,
        attempt_floor: int | None = None,
    ) -> tuple[_chain.StageRunResult, _chain.ArrayAggregation | None] | None:
        from services.orchestrator import chain_forecast_execution

        return chain_forecast_execution._retry_partial_array_stage(
            self,
            stage,
            context,
            result,
            aggregation,
            had_partial_before_stage,
            last_partial_before_stage,
            confirmed_master=confirmed_master,
            attempt_floor=attempt_floor,
        )

    @staticmethod
    def _reindexed_basins_for_task_ids(
        basins: _chain.Sequence[_chain.Mapping[str, _chain.Any]], task_ids: _chain.Sequence[int]
    ) -> list[dict[str, _chain.Any]]:
        by_task_id = {int(basin.get("task_id", index)): dict(basin) for index, basin in enumerate(basins)}
        reindexed: list[dict[str, _chain.Any]] = []
        for new_task_id, task_id in enumerate(task_ids):
            entry = dict(by_task_id[int(task_id)])
            entry["task_id"] = new_task_id
            entry["original_task_id"] = int(entry.get("original_task_id", task_id))
            reindexed.append(entry)
        return reindexed

    @staticmethod
    def _chain_stage_execution_dependencies() -> _chain.chain_stage_execution.StageExecutionDependencies:
        return _chain.chain_stage_execution.StageExecutionDependencies(
            terminal_job_statuses=frozenset(_chain.TERMINAL_JOB_STATUSES),
            pipeline_job_id=_chain._pipeline_job_id,
            published_artifact_root_configured=_chain._published_artifact_root_configured,
            cycle_stage_idempotency_key=_chain._cycle_stage_idempotency_key,
            slurm_comment_for=_chain.slurm_comment_for,
            cycle_payload_model_id=_chain._cycle_payload_model_id,
            cycle_pipeline_job_model_id=_chain._cycle_pipeline_job_model_id,
            coerce_mapping=_chain._coerce_mapping,
            coerce_array_task_id=_chain._coerce_array_task_id,
            status_from_gateway_job=_chain._status_from_gateway_job,
            parse_gateway_time=_chain._parse_gateway_time,
            utcnow=_chain._utcnow,
            format_time=_chain._format_time,
            safe_pipeline_event_details=_chain._safe_pipeline_event_details,
            submission_runtime_root_contract=_chain._submission_runtime_root_contract,
            aggregation_error_code=_chain._aggregation_error_code,
            aggregation_error_message=_chain._aggregation_error_message,
            slurm_accounting_from_payload=_chain._slurm_accounting_from_payload,
            resource_metrics_from_payload=_chain._resource_metrics_from_payload,
            stage_task_result_evidence=_chain._stage_task_result_evidence,
            stage_status_message=_chain._stage_status_message,
            make_slurm_client_error=_chain.SlurmClientError,
            tile_publisher_cls=_chain.TilePublisher,
            publish_error_cls=_chain.PublishError,
            failure_payload=_chain.failure_payload,
            redact_payload=_chain.redact_payload,
        )

    def _submit_and_wait_cycle_stage(
        self,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        *,
        pipeline_job_id: str | None = None,
    ) -> tuple[_chain.StageRunResult, _chain.ArrayAggregation | None]:
        return _chain.chain_stage_execution.submit_and_wait_cycle_stage(
            self, stage, context, pipeline_job_id=pipeline_job_id
        )

    def _run_local_publish_stage(
        self, stage: _chain.StageDefinition, context: _chain.CycleOrchestrationContext, *, pipeline_job_id: str
    ) -> _chain.StageRunResult:
        return _chain.chain_stage_execution.run_local_publish_stage(
            self, stage, context, pipeline_job_id=pipeline_job_id
        )

    def _write_local_stage_log(self, log_uri: str, payload: _chain.Mapping[str, _chain.Any]) -> str:
        return _chain.chain_workspace.write_local_stage_log(
            self,
            log_uri,
            payload,
            redact_payload_fn=_chain.redact_payload,
            absolute_configured_path=_chain._absolute_configured_path,
            ensure_directory=_chain.ensure_directory_no_follow,
            atomic_write_bytes=_chain.atomic_write_bytes_no_follow,
            safe_filesystem_error_cls=_chain.SafeFilesystemError,
        )

    def _resume_cycle_stage(
        self, stage: _chain.StageDefinition, context: _chain.CycleOrchestrationContext, job: dict[str, _chain.Any]
    ) -> tuple[_chain.StageRunResult, _chain.ArrayAggregation | None]:
        return _chain.chain_stage_execution.resume_cycle_stage(self, stage, context, job)

    def _poll_cycle_stage_until_terminal(
        self,
        *,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        pipeline_job_id: str,
        initial_job: dict[str, _chain.Any],
        initial_status: str,
        log_publication: _chain.DisplayLogPublication | None,
    ) -> _chain.TerminalJobObservation:
        return _chain.chain_stage_execution.poll_cycle_stage_until_terminal(
            self,
            stage=stage,
            context=context,
            pipeline_job_id=pipeline_job_id,
            initial_job=initial_job,
            initial_status=initial_status,
            log_publication=log_publication,
        )

    def _record_cycle_stage_poll_timeout(
        self,
        *,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        pipeline_job_id: str,
        job: dict[str, _chain.Any],
        current_status: str,
        log_publication: _chain.DisplayLogPublication | None,
    ) -> _chain.TerminalJobObservation:
        return _chain.chain_stage_execution.record_cycle_stage_poll_timeout(
            self,
            stage=stage,
            context=context,
            pipeline_job_id=pipeline_job_id,
            job=job,
            current_status=current_status,
            log_publication=log_publication,
        )

    def _submit_array_stage(
        self,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        tasks: list[dict[str, _chain.Any]],
        manifest: dict[str, _chain.Any],
    ) -> dict[str, _chain.Any]:
        return _chain.chain_stage_execution.submit_array_stage(self, stage, context, tasks, manifest)

    def _slurm_submission_manifest(self, manifest: _chain.Mapping[str, _chain.Any]) -> dict[str, _chain.Any]:
        return _chain.chain_stage_execution.slurm_submission_manifest(self, manifest)

    def _aggregate_array_stage(
        self,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        slurm_job_id: str,
        terminal: dict[str, _chain.Any],
        pipeline_job_id: str,
    ) -> _chain.ArrayAggregation:
        return _chain.chain_array_accounting.aggregate_array_stage(
            self, stage, context, slurm_job_id, terminal, pipeline_job_id, deps=_chain._array_accounting_dependencies()
        )

    def _require_complete_array_accounting(
        self,
        aggregation: _chain.ArrayAggregation,
        *,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        slurm_job_id: str,
    ) -> _chain.ArrayAggregation:
        return _chain.chain_array_accounting.require_complete_array_accounting(
            aggregation, stage=stage, context=context, slurm_job_id=slurm_job_id
        )

    def _record_cycle_stage_status_override(
        self,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        pipeline_job_id: str,
        terminal: dict[str, _chain.Any],
        aggregation: _chain.ArrayAggregation,
        log_uri: str | None,
        *,
        master_slurm_job_id: str,
    ) -> dict[str, _chain.Any]:
        return _chain.chain_array_accounting.record_cycle_stage_status_override(
            self,
            stage,
            context,
            pipeline_job_id,
            terminal,
            aggregation,
            log_uri,
            master_slurm_job_id=master_slurm_job_id,
            deps=_chain._array_accounting_dependencies(),
        )

    def _record_cycle_stage_accounting_event(
        self,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        pipeline_job_id: str,
        terminal: _chain.Mapping[str, _chain.Any],
        *,
        log_uri: str | None,
    ) -> None:
        _chain.chain_array_accounting.record_cycle_stage_accounting_event(
            self,
            stage,
            context,
            pipeline_job_id,
            terminal,
            log_uri=log_uri,
            deps=_chain._array_accounting_dependencies(),
        )

    def _record_cycle_stage_accounting_gap(
        self,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        pipeline_job_id: str,
        *,
        slurm_job_id: str,
        message: str,
        details: _chain.Mapping[str, _chain.Any],
    ) -> None:
        _chain.chain_array_accounting.record_cycle_stage_accounting_gap(
            self,
            stage,
            context,
            pipeline_job_id,
            slurm_job_id=slurm_job_id,
            message=message,
            details=details,
            deps=_chain._array_accounting_dependencies(),
        )

    def _after_cycle_stage_terminal(
        self,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        result_status: str,
        terminal: dict[str, _chain.Any],
        aggregation: _chain.ArrayAggregation | None,
    ) -> None:
        from services.orchestrator import chain_forecast_execution

        return chain_forecast_execution._after_cycle_stage_terminal(
            self, stage, context, result_status, terminal, aggregation
        )

    def _reserve_cycle_stage(
        self,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        pipeline_job_id: str,
        idempotency_key: str,
        *,
        forcing_member_tasks: _chain.Sequence[_chain.Mapping[str, _chain.Any]] | None = None,
    ) -> _chain.ReservationResult | None:
        """Phase 1 durable reservation; best-effort for legacy repositories.

        Returns the ``ReservationResult`` so the submit path can gate sbatch on
        the DB win/lose signal (skip when a concurrent pass already reserved an
        active candidate). ``None`` only for legacy repositories without the
        reservation surface (gate is a no-op there).
        """
        if not hasattr(self.repository, "reserve_pipeline_job"):
            return None
        reservation_evidence = None
        missing_output_recompute_model_ids: tuple[str, ...] = ()
        if (
            getattr(self.repository, "supports_accepted_submit_reconcile", False)
            and _chain.chain_stage_execution.is_forecast_cohort_stage(stage)
        ):
            submission_attempt = reservation_submission_attempt(pipeline_job_id, context.retry_attempt)
            members = canonical_forecast_cohort_members(
                source_id=context.source_id,
                cycle_time=context.cycle_time,
                basins=context.active_basins,
            )
            # #1183: reservation time is the only point on the accepted-submit
            # path that still holds the warm-start selection.  Terminal
            # accounting (reconcile side) sees Slurm facts only, so the
            # identity is captured here, per model, and read back when the
            # per-model terminal rows are built.
            init_state_identities = canonical_forecast_cohort_init_state_identities(
                basins=context.active_basins,
            )
            # #1157: same reservation-time capture, for the other half of the
            # §8.7 story.  The scheduler's decision for each basin is visible
            # only here; recording WHICH models this submission reruns under
            # quarantine is what lets the breaker distinguish a failed
            # convergence attempt from an unrelated whitelisted resubmit that
            # merely re-recorded the same stale token.
            quarantine_rerun_model_ids = canonical_quarantine_rerun_model_ids(
                basins=context.active_basins,
            )
            # r3-02: same capture for a confirmed strict warm-start budget
            # re-entry.  The stamp is the budget confirmation's pin; the
            # stage-scoped attempt can not be, because a re-entry minted under
            # another job-id prefix restarts its retry suffix.
            budget_reentry_model_ids = canonical_budget_reentry_model_ids(
                basins=context.active_basins,
            )
            # #3478: same capture, for the output-absence recompute cap's count.
            # One scheduler decision is one recompute: a forecast this invocation
            # reserves again (inline stage retry, partial-array nested retry)
            # carries the same basin evidence and records only the models no
            # earlier reservation of the invocation recorded.
            missing_output_recompute_model_ids = tuple(
                model_id
                for model_id in canonical_missing_output_recompute_model_ids(basins=context.active_basins)
                if model_id not in context.missing_output_recompute_stamped_model_ids
            )
            expected_user = self.config.reconcile_slurm_user
            expected_account = self.config.reconcile_slurm_account
            reservation_evidence = {
                "accepted_submit_contract_version": ACCEPTED_SUBMIT_CONTRACT_VERSION,
                "slurm_comment": _chain.slurm_comment_for(idempotency_key),
                "cohort_members": list(members),
                INIT_STATE_IDENTITY_FIELD: list(init_state_identities),
                QUARANTINE_RERUN_PROVENANCE_FIELD: list(quarantine_rerun_model_ids),
                BUDGET_REENTRY_PROVENANCE_FIELD: list(budget_reentry_model_ids),
                MISSING_OUTPUT_RECOMPUTE_PROVENANCE_FIELD: list(missing_output_recompute_model_ids),
                "restart_stage": "forecast",
                "submission_attempt": submission_attempt,
                "submission_attempt_started_at": datetime.now(UTC),
                "slurm_ownership_required": bool(expected_user and expected_account),
                "expected_slurm_user": expected_user,
                "expected_slurm_account": expected_account,
                "native_shud_resubmitted": _chain.chain_stage_execution.is_forecast_cohort_stage(stage),
            }
            # #2542: the master is minted above its members' largest floor, so
            # the reconcile needs each member's own floor to charge it.  Same
            # capture-once reservation shape as the provenance lists above;
            # written only when some basin carries a forecast floor.  A partial
            # nested retry narrows ``active_basins`` to the failed subset, so it
            # inherits the floors of the master it retries.
            retry_attempt_floors = (
                context.inherited_retry_attempt_floors
                if context.inherited_retry_attempt_floors is not None
                else cohort_retry_attempt_floors(context.active_basins, stage.stage)
            )
            if retry_attempt_floors:
                reservation_evidence[RETRY_ATTEMPT_FLOORS_FIELD] = retry_attempt_floors
        elif (
            getattr(self.repository, "supports_accepted_submit_reconcile", False)
            and is_forcing_array_stage(stage)
        ):
            submission_attempt = reservation_submission_attempt(pipeline_job_id, context.retry_attempt)
            expected_user = self.config.reconcile_slurm_user
            expected_account = self.config.reconcile_slurm_account
            if forcing_member_tasks is None:
                raise _chain.OrchestratorError(
                    "FORCING_SUBMIT_IDENTITY_UNAVAILABLE",
                    "forcing reservation requires the exact pre-Gateway task mapping",
                    {"stage": stage.stage, "pipeline_job_id": pipeline_job_id},
                )
            forcing_members = canonical_forcing_cohort_members(tasks=forcing_member_tasks)
            reservation_evidence = {
                "slurm_comment": forcing_attempt_comment_for(idempotency_key, submission_attempt),
                "cohort_members": list(forcing_members),
                "restart_stage": "forcing",
                "submission_attempt": submission_attempt,
                "submission_attempt_started_at": datetime.now(UTC),
                "slurm_ownership_required": bool(expected_user and expected_account),
                "expected_slurm_user": expected_user,
                "expected_slurm_account": expected_account,
            }
            if not forcing_member_identity_is_complete(
                {
                    "job_id": pipeline_job_id,
                    "run_id": context.run_id,
                    "source_id": context.source_id,
                    "cycle_id": context.cycle_id,
                    "stage": stage.stage,
                    "job_type": stage.job_type,
                    "idempotency_key": idempotency_key,
                    **reservation_evidence,
                }
            ):
                raise _chain.OrchestratorError(
                    "FORCING_SUBMIT_IDENTITY_UNAVAILABLE",
                    "forcing reservation requires complete pre-Gateway member identity",
                    {"stage": stage.stage, "pipeline_job_id": pipeline_job_id},
                )
        row_model_id = accepted_submit_pipeline_job_model_id(
            supports_accepted_submit_reconcile=getattr(
                self.repository, "supports_accepted_submit_reconcile", False
            ),
            stage=stage.stage,
            job_type=stage.job_type,
            model_id=_chain._cycle_pipeline_job_model_id(context),
        )
        downstream_stage = DOWNSTREAM_STAGE_ALIASES.get(str(stage.stage or stage.job_type or ""))
        if (
            reservation_evidence is None
            and getattr(self.repository, "supports_accepted_submit_reconcile", False)
            and downstream_stage in _MEMBER_RECORDING_DOWNSTREAM_STAGES
            and row_model_id in (None, "")
        ):
            # #2603 B4: a model-less downstream cohort row records exactly which
            # candidates it runs for, so its failure (and success) is attributed
            # to its members by its own list -- including a strict-subset
            # restart cohort.  Members only: no accepted-submit master marker,
            # so the row keeps its plain (non-master) contract.
            reservation_evidence = {
                "cohort_members": [
                    {**member, "restart_stage": downstream_stage}
                    for member in canonical_forecast_cohort_members(
                        source_id=context.source_id,
                        cycle_time=context.cycle_time,
                        basins=context.active_basins,
                    )
                ]
            }
        reserve_kwargs = {
            "idempotency_key": idempotency_key,
            "job_id": pipeline_job_id,
            "run_id": context.run_id,
            "cycle_id": context.cycle_id,
            "job_type": stage.job_type,
            "model_id": row_model_id,
            "stage": stage.stage,
            "candidate_id": context.run_id,
        }
        if reservation_evidence is not None:
            if _chain.chain_stage_execution.is_forecast_cohort_stage(stage):
                reservation_evidence["cohort_digest"] = forecast_cohort_digest(
                    {"source_id": context.source_id, **reserve_kwargs, **reservation_evidence}
                )
            reserve_kwargs["reservation_evidence"] = reservation_evidence
        reservation = _chain.reserve_candidate(self.repository, **reserve_kwargs)
        # #3478: the models count as stamped once THIS pass wrote the row that
        # carries them (a fresh reserve or a reclaim); a lost reservation wrote
        # nothing, so a later reservation of the invocation may still stamp them.
        if missing_output_recompute_model_ids and getattr(reservation, "created", False) is True:
            context.missing_output_recompute_stamped_model_ids.update(missing_output_recompute_model_ids)
        return reservation

    def _reservation_already_inflight(self, reservation: _chain.ReservationResult | None) -> bool:
        """True when THIS pass lost the reservation and must NOT sbatch.

        Gate for the submit path: a loss (``created=False``) means this pass
        neither inserted a fresh reservation nor reclaimed a dead one, so another
        row genuinely holds the idempotency_key in a live state (or a concurrent
        take-over won) — this pass skips submission. A dead, re-submittable row
        (``submission_failed`` / ``reservation_lost``, never bound) is instead
        taken over atomically inside ``reserve_candidate`` (via
        ``reclaim_pipeline_job_reservation``), turning that case into
        ``created=True`` — so it never reaches this gate. No re-read status is
        consulted here, hence no TOCTOU double-submit.
        """
        return reservation is not None and reservation.already_inflight and (not reservation.created)

    def _bind_cycle_stage_reservation(
        self, idempotency_key: str, *, slurm_job_id: str, array_task_id: int | None
    ) -> None:
        """Phase 2 atomic bind; best-effort for legacy repositories."""
        if not hasattr(self.repository, "bind_pipeline_job_reservation"):
            return
        _chain.bind_reservation(
            self.repository,
            idempotency_key=idempotency_key,
            slurm_job_id=slurm_job_id,
            status="submitted",
            array_task_id=array_task_id,
        )

    def _before_cycle_stage_submit(
        self, stage: _chain.StageDefinition, context: _chain.CycleOrchestrationContext
    ) -> None:
        if stage.stage == "download":
            self.repository.update_forecast_cycle_status(
                source_id=context.source_id, cycle_time=context.cycle_time, status="downloading"
            )
        elif stage.stage == "forecast":
            self.repository.update_forecast_cycle_status(
                source_id=context.source_id, cycle_time=context.cycle_time, status="forecast_running"
            )

    def _record_submission_failure(
        self,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        error: Exception,
        *,
        pipeline_job_id: str | None = None,
        persist_pipeline_job: bool = True,
        persist_pipeline_event: bool = True,
        recorded_error_code: str | None = None,
    ) -> _chain.StageRunResult:
        from services.orchestrator import chain_forecast_submission

        return chain_forecast_submission._record_submission_failure(
            self,
            stage,
            context,
            error,
            pipeline_job_id=pipeline_job_id,
            persist_pipeline_job=persist_pipeline_job,
            persist_pipeline_event=persist_pipeline_event,
            recorded_error_code=recorded_error_code,
        )

    def _skip_duplicate_submission(
        self,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        pipeline_job_id: str,
        reservation: _chain.ReservationResult | None,
    ) -> _chain.StageRunResult:
        from services.orchestrator import chain_forecast_submission

        return chain_forecast_submission._skip_duplicate_submission(self, stage, context, pipeline_job_id, reservation)

    def _apply_array_progress(
        self,
        stage: _chain.StageDefinition,
        context: _chain.CycleOrchestrationContext,
        aggregation: _chain.ArrayAggregation,
    ) -> None:
        _chain.chain_array_accounting.apply_array_progress(
            self, stage, context, aggregation, deps=_chain._array_accounting_dependencies()
        )

    def _success_cycle_status(self, stage: _chain.StageDefinition, context: _chain.CycleOrchestrationContext) -> str:
        if not context.had_partial:
            return stage.success_cycle_status
        if stage.stage in {"parse", "state_save_qc"}:
            return "parsed_partial"
        if stage.stage in {"forcing", "forecast"}:
            return "forcing_ready_partial"
        return context.last_partial_status or stage.success_cycle_status

    def _partial_cycle_status(self, stage: _chain.StageDefinition) -> str:
        if stage.stage in {"parse", "state_save_qc"}:
            return "parsed_partial"
        return "forcing_ready_partial"

    def _build_cycle_stage_manifest(
        self, stage: _chain.StageDefinition, context: _chain.CycleOrchestrationContext
    ) -> dict[str, _chain.Any]:
        return _chain.chain_manifests.build_cycle_stage_manifest(
            self,
            stage,
            context,
            model_run_stage_evidence=_chain._model_run_stage_evidence,
            publish_quality_state=_chain._publish_quality_state,
            cycle_residual_blockers=_chain._cycle_residual_blockers,
        )

    def _write_cycle_manifest_index(
        self,
        context: _chain.CycleOrchestrationContext,
        stage: _chain.StageDefinition,
        tasks: list[dict[str, _chain.Any]],
    ) -> _chain.Path:
        return _chain.chain_manifests.write_cycle_manifest_index(self, context, stage, tasks)

    def _prepare_forecast_runtime_manifests(
        self, stage: _chain.StageDefinition, context: _chain.CycleOrchestrationContext
    ) -> None:
        _chain.chain_manifests.prepare_forecast_runtime_manifests(
            self, stage, context, assembly_payload_from_runtime_manifest=_chain._assembly_payload_from_runtime_manifest
        )

    def _mark_staged_hydro_runs_failed(
        self, run_ids: _chain.Sequence[str], *, error_code: str, error_message: str
    ) -> None:
        for run_id in run_ids:
            try:
                self.repository.update_hydro_run_status(
                    run_id, "failed", error_code=error_code, error_message=error_message
                )
            except Exception:
                continue

    def _build_forecast_runtime_manifest(
        self, context: _chain.CycleOrchestrationContext, basin: _chain.Mapping[str, _chain.Any]
    ) -> dict[str, _chain.Any]:
        return _chain.chain_manifests.build_forecast_runtime_manifest(
            self,
            context,
            basin,
            assembly_builder=_chain.build_model_run_assembly,
            forecast_state_checkpoint_hours=_chain._forecast_state_checkpoint_hours,
        )

    def _validate_forecast_runtime_manifest(
        self, manifest_path: _chain.Path, manifest: _chain.Mapping[str, _chain.Any], *, task_index: int
    ) -> None:
        _chain.chain_manifests.validate_forecast_runtime_manifest(self, manifest_path, manifest, task_index=task_index)

    def _reindexed_manifest_entries(
        self, basins: _chain.Sequence[_chain.Mapping[str, _chain.Any]]
    ) -> list[dict[str, _chain.Any]]:
        return _chain.chain_manifests.reindexed_manifest_entries(
            self,
            basins,
            reindex_builder=_chain.build_reindexed_manifest,
            assembly_builder=_chain.build_model_run_assembly,
        )

    def _normalize_cycle_basins(
        self,
        basins: _chain.Sequence[_chain.Mapping[str, _chain.Any] | _chain.ModelContext],
        source_id: str,
        cycle_time: _chain.datetime,
    ) -> list[dict[str, _chain.Any]]:
        return _chain.chain_forecast_cycle.normalize_cycle_basins(self, basins, source_id, cycle_time)

    def _apply_cohort_warm_start(
        self, basins: _chain.Sequence[dict[str, _chain.Any]], source_id: str, cycle_time: _chain.datetime
    ) -> None:
        _chain.chain_forecast_cycle.apply_cohort_warm_start(self, basins, source_id, cycle_time)

    def _validate_cycle_basin_identities(
        self,
        basins: _chain.Sequence[_chain.Mapping[str, _chain.Any]],
        source_id: str,
        cycle_time: _chain.datetime,
        cycle_id: str,
    ) -> None:
        _chain.chain_forecast_cycle.validate_cycle_basin_identities(self, basins, source_id, cycle_time, cycle_id)

    def _query_pipeline_jobs_by_cycle(self, cycle_id: str) -> list[dict[str, _chain.Any]]:
        return _chain.chain_forecast_cycle.query_pipeline_jobs_by_cycle(self, cycle_id)

    def _query_pipeline_jobs_for_cycle_context(
        self, context: _chain.CycleOrchestrationContext
    ) -> list[dict[str, _chain.Any]]:
        return _chain.chain_forecast_cycle.query_pipeline_jobs_for_cycle_context(self, context)

    def _find_existing_stage_job(
        self,
        jobs: _chain.Sequence[_chain.Mapping[str, _chain.Any]],
        stage: _chain.StageDefinition,
        *,
        context: _chain.CycleOrchestrationContext,
    ) -> dict[str, _chain.Any] | None:
        return _chain.chain_forecast_cycle.find_existing_stage_job(self, jobs, stage, context=context)

    @staticmethod
    def _job_matches_stage(job: _chain.Mapping[str, _chain.Any], stage: _chain.StageDefinition) -> bool:
        return _chain.chain_forecast_cycle.job_matches_stage(job, stage)

    @staticmethod
    def _job_needs_submission(job: _chain.Mapping[str, _chain.Any]) -> bool:
        return _chain.chain_forecast_cycle.job_needs_submission(job)


def _verified_accepted_submit_forecast_retry(job: _chain.Mapping[str, _chain.Any]) -> bool:
    """Allow the reclaim shortcut only for reconcile-verified forecast cohorts."""

    return bool(
        job.get("submit_outcome") in {"accepted", "submit_result_ambiguous"}
        and job.get("reconciliation_source") == "slurm_exact_comment"
        and job.get("reconciliation_decision")
        in {"absence_retry_permitted", _OPERATOR_VERIFIED_ABSENCE_DECISION}
        and job.get("matched_slurm_job_id") is None
        and forecast_cohort_identity_is_valid(job)
    )


def _operator_recovery_attested(job: _chain.Mapping[str, _chain.Any]) -> bool:
    """True for a released row an operator has explicitly attested (#1748).

    Deliberately NOT part of ``_verified_accepted_submit_forecast_retry``: that
    predicate is a reconcile-side *proof* of absence and must stay byte-identical.
    This is an operator *attestation* -- on a cluster whose accounting does not
    store job comments absence is unprovable, so the judgement sits with the
    human.  Narrowed to the released terminal so the marker can never revive any
    other shape.
    """

    return bool(
        job.get(OPERATOR_RECOVERY_ATTESTATION_FIELD) not in (None, "")
        # The call site already gates on ``status``, but the narrowing has to
        # live here too or the predicate is unsafe to read -- and to reuse -- in
        # isolation: a ``pending`` successor that somehow inherited both the
        # attestation and the released decision would otherwise pass. Checking
        # it here closes that shape at the consumer no matter how the write side
        # evolves (#1804).
        and str(job.get("status") or "") == "reservation_lost"
        and job.get("reconciliation_decision") == IDENTITY_MISMATCH_RELEASED_DECISION
        # Both bindings are treated the same way the recovery API's own
        # admission guard treats them; an asymmetric ``is None`` here would let
        # an empty-string-bound row through if a writer ever produced one.
        and job.get("slurm_job_id") in (None, "")
        and job.get("matched_slurm_job_id") in (None, "")
    )
