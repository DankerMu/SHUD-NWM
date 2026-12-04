from __future__ import annotations

import tempfile
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from packages.common.object_store import LocalObjectStore, sha256_bytes
from services.orchestrator.chain import (
    CycleOrchestrationContext,
    ForecastOrchestrator,
    OrchestratorConfig,
    scenario_for_source,
)
from services.orchestrator.file_orchestration_journal import FileOrchestrationJournalRepository
from workers.forcing_producer import (
    CanonicalProduct,
    ForcingProducer,
    ForcingProducerConfig,
    InterpolationWeight,
    MetStation,
    parse_cycle_time,
)
from workers.forcing_producer.producer import ForcingComponent, ForcingTimeseriesRow
from workers.forcing_producer.store import PsycopgForcingRepository


def test_scenario_for_source_maps_forecast_sources() -> None:
    assert scenario_for_source("GFS") == "forecast_gfs_deterministic"
    assert scenario_for_source("IFS") == "forecast_ifs_deterministic"
    assert scenario_for_source("custom") == "forecast_custom_deterministic"


@pytest.mark.parametrize(
    "horizon_fields",
    [
        pytest.param({"max_lead_hours": 144}, id="max_lead_hours_fallback"),
        # The shape the scheduler hands over (scheduler_candidate_manifest): both keys.
        pytest.param({"forecast_horizon_hours": 144, "max_lead_hours": 144}, id="production_both_keys"),
    ],
)
def test_ifs_06z_basin_max_lead_hours_sets_runtime_manifest_and_hydro_run_end_time(
    tmp_path: Path, horizon_fields: dict[str, int]
) -> None:
    """ifs-forecast-integration "06/18 cycle end_time": the cycle path, not a run context.

    A basin of an IFS 06z cycle whose horizon is 144 h -- as the scheduler hands it
    over (``forecast_horizon_hours`` and ``max_lead_hours``), or through the
    ``max_lead_hours`` fallback alone -- gets a 144 h runtime manifest instead of
    the configured 168 h default, and the hydro run row the file journal creates
    from that manifest carries the same ``end_time``.
    """

    orchestrator = _build_context_orchestrator(tmp_path, source_id="IFS")
    assert orchestrator.config.forecast_horizon_hours == 168
    cycle_time = _dt("2026-05-07T06:00:00Z")
    basin = {
        "model_id": "demo_model",
        "basin_id": "basin",
        "basin_version_id": "basin_v1",
        "river_network_version_id": "rivnet_v1",
        "segment_count": 1,
        "model_package_uri": "models/demo_model/package/",
        **horizon_fields,
    }
    basins = orchestrator._normalize_cycle_basins([basin], "IFS", cycle_time)
    assert basins[0].get("forecast_horizon_hours") == horizon_fields.get("forecast_horizon_hours")
    context = CycleOrchestrationContext(
        source_id="IFS",
        cycle_time=cycle_time,
        cycle_id=basins[0]["cycle_id"],
        run_id="cycle_run",
        all_basins=basins,
        active_basins=list(basins),
    )

    manifest = orchestrator._build_forecast_runtime_manifest(context, basins[0])

    assert manifest["run_id"] == "fcst_ifs_2026050706_demo_model"
    assert manifest["forecast_horizon_hours"] == 144
    assert manifest["end_time"] == "2026-05-13T06:00:00Z"

    journal = FileOrchestrationJournalRepository(tmp_path / "journal")
    journal.ensure_forecast_cycle(source_id="IFS", cycle_time=cycle_time)
    row, _ = journal.create_hydro_run_from_basin(basins[0], manifest)

    assert row["run_id"] == "fcst_ifs_2026050706_demo_model"
    assert _dt(row["end_time"]) == cycle_time + timedelta(hours=144)


def test_ifs_forcing_uses_surface_pressure_shortwave_and_precip_conversion(tmp_path: Path) -> None:
    store = LocalObjectStore(tmp_path)
    cycle_time = parse_cycle_time("2026050706")
    products = _write_ifs_products(store, cycle_time=cycle_time, forecast_hours=(0, 3))
    repository = FakeForcingRepository(products=products)
    producer = _build_forcing_producer(tmp_path, repository, store)

    result = producer.produce(source_id="IFS", cycle_time=cycle_time, model_id="demo_model")

    assert result.status == "forcing_ready"
    assert result.forcing_version_id == "forc_ifs_2026050706_demo_model"
    assert result.timestep_count == 2
    component_variables = {component.variable for component in repository.components}
    assert "surface_pressure" in component_variables
    assert "pressure_surface" not in component_variables
    assert "shortwave_down" in component_variables
    assert "net_radiation" not in component_variables
    assert _row_value(repository.timeseries, "PRCP", cycle_time + timedelta(hours=3)) == pytest.approx(16.0)
    assert _row_value(repository.timeseries, "Rn", cycle_time + timedelta(hours=3)) == pytest.approx(500.0)
    assert _row_value(repository.timeseries, "Press", cycle_time + timedelta(hours=3)) == pytest.approx(100000.0)


def test_fallback_query_uses_stripped_nonblank_checksum_predicate() -> None:
    class CapturingRepository(PsycopgForcingRepository):
        def __init__(self) -> None:
            super().__init__("postgresql://example")
            self.statement = ""

        def _fetch_all(self, statement: str, parameters: tuple[Any, ...]) -> list[dict[str, Any]]:
            self.statement = statement
            assert parameters == (
                "gfs",
                parse_cycle_time("2026050700"),
                parse_cycle_time("2026050703"),
                ["shortwave_down"],
            )
            return []

    repository = CapturingRepository()

    assert (
        repository.list_fallback_canonical_products(
            source_id="gfs",
            start_time=parse_cycle_time("2026050700"),
            end_time=parse_cycle_time("2026050703"),
            variables=["shortwave_down"],
        )
        == ()
    )
    assert "NULLIF(BTRIM(cmp.checksum), '') IS NOT NULL" in repository.statement
    assert "cmp.checksum <> ''" not in repository.statement


def test_ifs_max_lead_hours_limits_forcing_range(tmp_path: Path) -> None:
    store = LocalObjectStore(tmp_path)
    cycle_time = parse_cycle_time("2026050718")
    products = _write_ifs_products(store, cycle_time=cycle_time, forecast_hours=(0, 3, 144, 147))
    repository = FakeForcingRepository(products=products)
    producer = _build_forcing_producer(tmp_path, repository, store)

    result = producer.produce(
        source_id="IFS",
        cycle_time=cycle_time,
        model_id="demo_model",
        max_lead_hours=144,
    )

    valid_times = {row.valid_time for row in repository.timeseries}
    assert result.timestep_count == 3
    assert max(valid_times) == cycle_time + timedelta(hours=144)
    assert cycle_time + timedelta(hours=147) not in valid_times
    assert repository.forcing_versions[result.forcing_version_id]["lineage_json"]["max_lead_hours"] == 144


def test_ifs_max_lead_filter_runs_before_completeness_validation(tmp_path: Path) -> None:
    store = LocalObjectStore(tmp_path)
    cycle_time = parse_cycle_time("2026050718")
    products = tuple(
        product
        for product in _write_ifs_products(store, cycle_time=cycle_time, forecast_hours=(0, 3, 144, 147))
        if not (product.lead_time_hours == 147 and product.variable == "net_radiation")
    )
    repository = FakeForcingRepository(products=products)
    producer = _build_forcing_producer(tmp_path, repository, store)

    result = producer.produce(
        source_id="IFS",
        cycle_time=cycle_time,
        model_id="demo_model",
        max_lead_hours=144,
    )

    assert result.status == "forcing_ready"
    assert result.timestep_count == 3


def test_gfs_and_ifs_orchestrators_use_their_source_default_scenario_ids(tmp_path: Path) -> None:
    gfs_orchestrator = _build_context_orchestrator(tmp_path / "gfs", source_id="GFS")
    ifs_orchestrator = _build_context_orchestrator(tmp_path / "ifs", source_id="IFS")

    assert gfs_orchestrator._forecast_scenario_id("GFS") == "forecast_gfs_deterministic"
    assert ifs_orchestrator._forecast_scenario_id("IFS") == "forecast_ifs_deterministic"


def test_explicit_scenario_id_override_is_preserved_for_ifs_source(tmp_path: Path) -> None:
    object_root = tmp_path / "object-store"
    config = OrchestratorConfig(
        workspace_root=tmp_path / "workspace",
        object_store_root=object_root,
        source_id="GFS",
        scenario_id="custom_forecast_scenario",
        poll_interval_seconds=0,
        job_timeout_seconds=5,
    )
    orchestrator = ForecastOrchestrator(
        config=config,
        repository=NoopRepository(),
        object_store=LocalObjectStore(object_root),
        slurm_client=ImmediateSlurmClient(),
    )

    assert orchestrator._forecast_scenario_id("IFS") == "custom_forecast_scenario"


class FakeForcingRepository:
    def __init__(self, *, products: Sequence[CanonicalProduct]) -> None:
        self.products = tuple(products)
        self.station = MetStation(
            "station_1",
            "basin_v1",
            0.0,
            0.0,
            10.0,
            "forcing_grid",
            properties_json={"shud_forcing_index": 1, "forcing_filename": "station_1.csv"},
        )
        self.interp_weights: list[InterpolationWeight] = []
        self.forcing_versions: dict[str, dict[str, Any]] = {}
        self.components: list[ForcingComponent] = []
        self.timeseries: list[ForcingTimeseriesRow] = []
        self.cycle_updates: list[dict[str, Any]] = []

    def resolve_model_basin_version(self, *, model_id: str) -> str:
        assert model_id == "demo_model"
        return "basin_v1"

    def load_met_stations(self, *, basin_version_id: str) -> tuple[MetStation, ...]:
        assert basin_version_id == "basin_v1"
        return (self.station,)

    def list_canonical_products(self, *, source_id: str, cycle_time: datetime) -> tuple[CanonicalProduct, ...]:
        return tuple(
            product for product in self.products if product.source_id == source_id and product.cycle_time == cycle_time
        )

    def list_fallback_canonical_products(
        self,
        *,
        source_id: str,
        start_time: datetime,
        end_time: datetime,
        variables: Sequence[str],
    ) -> tuple[CanonicalProduct, ...]:
        del source_id, start_time, end_time, variables
        return ()

    def load_interp_weights(
        self,
        *,
        source_id: str,
        grid_id: str,
        model_id: str,
    ) -> tuple[InterpolationWeight, ...]:
        return tuple(
            weight
            for weight in self.interp_weights
            if weight.source_id == source_id and weight.grid_id == grid_id and weight.model_id == model_id
        )

    def upsert_interp_weights(self, weights: Sequence[InterpolationWeight]) -> None:
        self.interp_weights.extend(weights)

    def get_forcing_version(self, *, source_id: str, cycle_time: datetime, model_id: str) -> dict[str, Any] | None:
        for record in self.forcing_versions.values():
            if (
                record["source_id"] == source_id
                and record["cycle_time"] == cycle_time
                and record["model_id"] == model_id
            ):
                return dict(record)
        return None

    def upsert_forcing_version(self, record: Mapping[str, Any]) -> dict[str, Any]:
        stored = dict(record)
        self.forcing_versions[str(stored["forcing_version_id"])] = stored
        return stored

    def finalize_forcing_version(self, forcing_version_id: str, checksum: str) -> dict[str, Any]:
        self.forcing_versions[forcing_version_id]["checksum"] = checksum
        return dict(self.forcing_versions[forcing_version_id])

    def replace_forcing_components(self, forcing_version_id: str, components: Sequence[ForcingComponent]) -> None:
        self.components = [
            component for component in self.components if component.forcing_version_id != forcing_version_id
        ]
        self.components.extend(components)

    def replace_forcing_timeseries(self, forcing_version_id: str, rows: Sequence[ForcingTimeseriesRow]) -> None:
        self.timeseries = [row for row in self.timeseries if row.forcing_version_id != forcing_version_id]
        self.timeseries.extend(rows)

    def update_forecast_cycle(self, **kwargs: Any) -> dict[str, Any]:
        self.cycle_updates.append(dict(kwargs))
        return dict(kwargs)


class ImmediateSlurmClient:
    def __init__(self) -> None:
        self.submissions: list[dict[str, Any]] = []

    def submit_job(self, payload: dict[str, Any]) -> dict[str, Any]:
        self.submissions.append(payload)
        stage = payload["manifest"]["stage"]
        return {
            "job_id": f"job_{len(self.submissions)}",
            "status": "succeeded",
            "stage": stage,
            "submitted_at": _fmt(_dt("2026-05-07T06:00:00Z")),
            "started_at": _fmt(_dt("2026-05-07T06:01:00Z")),
            "finished_at": _fmt(_dt("2026-05-07T06:02:00Z")),
            "exit_code": 0,
        }

    def get_job_status(self, job_id: str) -> dict[str, Any]:
        raise AssertionError(f"terminal job should not be polled: {job_id}")

    def fetch_logs(self, job_id: str) -> dict[str, Any]:
        return {"job_id": job_id, "logs": "ok"}


class NoopRepository:
    pass


def _build_context_orchestrator(tmp_path: Path, *, source_id: str) -> ForecastOrchestrator:
    object_root = tmp_path / "object-store"
    config = OrchestratorConfig(
        workspace_root=tmp_path / "workspace",
        object_store_root=object_root,
        source_id=source_id,
        poll_interval_seconds=0,
        job_timeout_seconds=5,
    )
    return ForecastOrchestrator(
        config=config,
        repository=NoopRepository(),
        object_store=LocalObjectStore(object_root),
        slurm_client=ImmediateSlurmClient(),
    )


def _build_forcing_producer(
    tmp_path: Path,
    repository: FakeForcingRepository,
    store: LocalObjectStore,
) -> ForcingProducer:
    config = ForcingProducerConfig(workspace_root=tmp_path, idw_neighbors=1)
    return ForcingProducer(config=config, repository=repository, object_store=store)


def _write_ifs_products(
    store: LocalObjectStore,
    *,
    cycle_time: datetime,
    forecast_hours: Sequence[int],
) -> tuple[CanonicalProduct, ...]:
    values_by_variable = {
        # Canonical IFS PRCP is now mm/day: the converter already applied 24 / step_hours
        # (per-step 2.0 mm over a 3h step -> 16.0 mm/day). Producer passes it through.
        "prcp_rate_or_amount": ("mm/day", 16.0),
        "air_temperature_2m": ("degC", 20.0),
        "relative_humidity_2m": ("0-1", 0.6),
        "wind_u_10m": ("m/s", 3.0),
        "wind_v_10m": ("m/s", 4.0),
        "surface_pressure": ("Pa", 100000.0),
        "net_radiation": ("W/m2", -50.0),
        "shortwave_down": ("W/m2", 500.0),
    }
    products: list[CanonicalProduct] = []
    compact_cycle = cycle_time.strftime("%Y%m%d%H")
    for forecast_hour in forecast_hours:
        valid_time = cycle_time + timedelta(hours=forecast_hour)
        for variable, (unit, value) in values_by_variable.items():
            product_id = f"IFS_{compact_cycle}_{variable}_f{forecast_hour:03d}"
            content = _netcdf_bytes(variable, value)
            object_uri = store.write_bytes_atomic(
                f"canonical/IFS/{compact_cycle}/{variable}/{product_id}.nc",
                content,
            )
            products.append(
                CanonicalProduct(
                    canonical_product_id=product_id,
                    source_id="IFS",
                    cycle_time=cycle_time,
                    valid_time=valid_time,
                    variable=variable,
                    unit=unit,
                    grid_id="ifs_grid",
                    object_uri=object_uri,
                    checksum=sha256_bytes(content),
                    native_time_resolution="3h",
                    native_spatial_resolution="0.25deg",
                    lead_time_hours=forecast_hour,
                )
            )
    return tuple(products)


def _netcdf_bytes(variable: str, value: float) -> bytes:
    import xarray as xr

    dataset = xr.Dataset(
        data_vars={variable: ("point", [value])},
        coords={
            "point": [0],
            "longitude": ("point", [0.0]),
            "latitude": ("point", [0.0]),
        },
    )
    try:
        with tempfile.NamedTemporaryFile(suffix=".nc") as temp_file:
            dataset.to_netcdf(temp_file.name, engine="netcdf4", format="NETCDF4")
            temp_file.seek(0)
            return temp_file.read()
    finally:
        dataset.close()


def _row_value(rows: Sequence[ForcingTimeseriesRow], variable: str, valid_time: datetime) -> float:
    matches = [row.value for row in rows if row.variable == variable and row.valid_time == valid_time]
    assert len(matches) == 1
    return matches[0]


def _dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)


def _fmt(value: datetime) -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
