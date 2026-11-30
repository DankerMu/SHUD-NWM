from __future__ import annotations

from typing import Literal


class ForecastOrchestratorRuntimeMixin:
    def _persist_gateway_logs(self, slurm_job_id: str, log_uri: str) -> Literal[False] | None:
        return _chain.chain_workspace.persist_gateway_logs(
            self,
            slurm_job_id,
            log_uri,
            coerce_mapping=_chain._coerce_mapping,
            absolute_configured_path=_chain._absolute_configured_path,
            ensure_directory=_chain.ensure_directory_no_follow,
            atomic_write_bytes=_chain.atomic_write_bytes_no_follow,
            safe_filesystem_error_cls=_chain.SafeFilesystemError,
            artifact_log_error_cls=_chain.ArtifactLogError,
        )

    def _log_uri_for_stage(
        self, *, source_id: str, cycle_time: _chain.datetime | None, run_id: str, job_id: str, stage: str
    ) -> str:
        return _chain.chain_workspace.log_uri_for_stage(
            self,
            source_id=source_id,
            cycle_time=cycle_time,
            run_id=run_id,
            job_id=job_id,
            stage=stage,
            published_artifact_root_configured=_chain._published_artifact_root_configured,
            utcnow=_chain._utcnow,
            log_stream_for_stage=_chain._log_stream_for_stage,
            normalize_source_id_fn=_chain.normalize_source_id,
            published_log_uri_fn=_chain.published_log_uri,
        )

    def _published_log_path(self, log_uri: str) -> _chain.Path | None:
        return _chain.chain_workspace.published_log_path(
            log_uri,
            absolute_configured_path=_chain._absolute_configured_path,
            published_log_relative_path_fn=_chain.published_log_relative_path,
        )

    def _build_run_context(
        self,
        source_id: str,
        cycle_time: _chain.datetime,
        model: _chain.ModelContext,
        forcing: _chain.ForcingContext,
        initial_state: _chain.InitialStateSelection | None = None,
        max_lead_hours: int | None = None,
    ) -> _chain.ForecastRunContext:
        from services.orchestrator import chain_forecast_state

        return chain_forecast_state._build_run_context(
            self, source_id, cycle_time, model, forcing, initial_state, max_lead_hours
        )

    def _forecast_scenario_id(self, source_id: str) -> str:
        from services.orchestrator import chain_forecast_state

        return chain_forecast_state._forecast_scenario_id(self, source_id)

    def _build_run_manifest(self, context: _chain.ForecastRunContext) -> dict[str, _chain.Any]:
        from services.orchestrator import chain_forecast_state

        return chain_forecast_state._build_run_manifest(self, context)

    def _state_passes_qc(self, state: _chain.StateSnapshot) -> bool:
        from services.orchestrator import chain_forecast_state

        return chain_forecast_state._state_passes_qc(self, state)

    def _select_forecast_initial_state(
        self,
        *,
        model_id: str,
        cycle_time: _chain.datetime,
        source_id: str | None = None,
        model_package_version: str | None = None,
        model_package_checksum: str | None = None,
        max_lead_hours: int | None = None,
        quarantine_required_lead_hours: int | None = None,
    ) -> _chain.InitialStateSelection:
        from services.orchestrator import chain_forecast_state

        return chain_forecast_state._select_forecast_initial_state(
            self,
            model_id=model_id,
            cycle_time=cycle_time,
            source_id=source_id,
            model_package_version=model_package_version,
            model_package_checksum=model_package_checksum,
            max_lead_hours=max_lead_hours,
            quarantine_required_lead_hours=quarantine_required_lead_hours,
        )

    def _select_strict_forecast_initial_state(
        self,
        *,
        model_id: str,
        cycle_time: _chain.datetime,
        source_id: str | None,
        model_package_version: str | None,
        model_package_checksum: str | None,
    ) -> _chain.InitialStateSelection:
        from services.orchestrator import chain_forecast_state

        return chain_forecast_state._select_strict_forecast_initial_state(
            self,
            model_id=model_id,
            cycle_time=cycle_time,
            source_id=source_id,
            model_package_version=model_package_version,
            model_package_checksum=model_package_checksum,
        )

    def _validate_prefilled_forecast_initial_state(
        self,
        basin: _chain.Mapping[str, _chain.Any],
        *,
        source_id: str | None,
        cycle_time: _chain.datetime,
        model_package_version: str | None,
        model_package_checksum: str | None,
    ) -> _chain.InitialStateSelection:
        from services.orchestrator import chain_forecast_state

        return chain_forecast_state._validate_prefilled_forecast_initial_state(
            self,
            basin,
            source_id=source_id,
            cycle_time=cycle_time,
            model_package_version=model_package_version,
            model_package_checksum=model_package_checksum,
        )

    def _resolve_prefilled_forecast_state(
        self,
        basin: _chain.Mapping[str, _chain.Any],
        *,
        model_id: str,
        cycle_time: _chain.datetime,
        source_id: str | None,
    ) -> _chain.StateSnapshot | None:
        from services.orchestrator import chain_forecast_state

        return chain_forecast_state._resolve_prefilled_forecast_state(
            self, basin, model_id=model_id, cycle_time=cycle_time, source_id=source_id
        )

    def _validate_prefilled_state_identity(
        self, basin: _chain.Mapping[str, _chain.Any], selection: _chain.InitialStateSelection
    ) -> None:
        from services.orchestrator import chain_forecast_state

        return chain_forecast_state._validate_prefilled_state_identity(self, basin, selection)

    def _validate_strict_forecast_state(
        self,
        state: _chain.StateSnapshot,
        *,
        model_id: str,
        cycle_time: _chain.datetime,
        source_id: str | None,
        model_package_version: str | None,
        model_package_checksum: str | None,
    ) -> _chain.InitialStateSelection:
        from services.orchestrator import chain_forecast_state

        return chain_forecast_state._validate_strict_forecast_state(
            self,
            state,
            model_id=model_id,
            cycle_time=cycle_time,
            source_id=source_id,
            model_package_version=model_package_version,
            model_package_checksum=model_package_checksum,
        )

    def _get_exact_forecast_state(
        self, *, model_id: str, cycle_time: _chain.datetime, source_id: str | None
    ) -> _chain.StateSnapshot | None:
        from services.orchestrator import chain_forecast_state

        return chain_forecast_state._get_exact_forecast_state(
            self, model_id=model_id, cycle_time=cycle_time, source_id=source_id
        )

    def _exact_or_latest_usable_state(
        self,
        *,
        model_id: str,
        cycle_time: _chain.datetime,
        before_time: _chain.datetime,
        source_id: str | None,
        lineage_cycle_id: str | None = None,
        lineage_lead_hours: int | None = None,
    ) -> _chain.StateSnapshot | None:
        from services.orchestrator import chain_forecast_state

        return chain_forecast_state._exact_or_latest_usable_state(
            self,
            model_id=model_id,
            cycle_time=cycle_time,
            before_time=before_time,
            source_id=source_id,
            lineage_cycle_id=lineage_cycle_id,
            lineage_lead_hours=lineage_lead_hours,
        )

    def _write_run_manifest(
        self, context: _chain.ForecastRunContext, manifest: dict[str, _chain.Any]
    ) -> None:
        _chain.chain_manifests.write_run_manifest(self, context, manifest)

    def _workspace_path(self, *parts: str) -> _chain.Path:
        return _chain.chain_workspace.workspace_path(self, *parts)

    def _safe_workspace_write_bytes(self, path: _chain.Path, content: bytes) -> _chain.Path:
        return _chain.chain_workspace.safe_workspace_write_bytes(
            self,
            path,
            content,
            workspace_relative_parts_fn=_chain._workspace_relative_parts,
            ensure_directory=_chain.ensure_directory_no_follow,
            atomic_write_bytes=_chain.atomic_write_bytes_no_follow,
        )

    def _safe_workspace_read_bytes(self, path: _chain.Path) -> bytes:
        return _chain.chain_workspace.safe_workspace_read_bytes(
            self,
            path,
            workspace_relative_parts_fn=_chain._workspace_relative_parts,
            read_bytes=_chain.read_bytes_no_follow,
        )


from services.orchestrator import chain as _chain  # noqa: E402
