"""Requirement-driven unit tests for ``TilePublisher.publish_qdown_cycle``.

These tests exercise the q_down display-publication contract. Because
``publish_qdown_cycle`` constructs its own SQLAlchemy engine internally (and
sqlite cannot resolve ``schema.table`` without an ATTACH on that same
connection), most success / identity / private-path assertions drive the
lower-level ``_publish_qdown_from_database``
entry point with a session whose connection has the schemas ATTACHed. The
``DATABASE_URL_MISSING`` case and the F6 public-entry happy path exercise the
public ``publish_qdown_cycle`` directly.

Contract (post q_down fix):
* layer_id / artifact keys embed the river_network_version_id segment so a single
  run that spans multiple river networks yields distinct, non-colliding layers:
  ``q_down_{run_id}_{network_segment}`` and
  ``tiles/hydro/{cycle_id}/q-down/{run_id}/{network_segment}/manifest.json``.
* When ``map.tile_layer`` exists each published layer is upserted + committed and
  lineage carries ``db_registered=True``; a missing table is tolerated
  (``db_registered=False``, no commit, never break).
* cycle manifest/lineage: ``source_run_ids`` is deduped (sorted set),
  ``published_basins`` counts distinct run_id, ``published_products`` counts the
  run x river_network rows.
* per-run identity skip (F5): in a multi-run cycle an identity-incomplete run is
  skipped (blocker accumulated, peers still publish); only if *every* run is
  incomplete does the cycle raise PUBLISH_IDENTITY_INCOMPLETE.
"""

from __future__ import annotations

import fcntl
import json
import os
import shutil
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from packages.common import safe_fs as safe_fs_module
from packages.common.copyback_guard import (
    COPYBACK_BATCH_LOCK_NAME,
    COPYBACK_LOCK_TIMEOUT_ENV,
    copyback_batch_lock,
)
from packages.common.object_store import LocalObjectStore, ObjectStoreError
from packages.common.redaction import redact_payload
from services.tile_publisher import publisher as publisher_module
from services.tile_publisher.publisher import (
    PublishError,
    PublishResult,
    TilePublisher,
    _copyback_temp_tree_key,
    _is_private_display_path,
    _object_tree_root_path,
    _parse_forcing_lineage,
    _replace_directory_tree_no_follow,
)

CYCLE_TIME = datetime(2024, 6, 1, 12, tzinfo=UTC)
COMPACT_TIME = "2024060112"
SOURCE_ID = "gfs"
CYCLE_ID = f"{SOURCE_ID}_{COMPACT_TIME}"


# --------------------------------------------------------------------------- #
# sqlite schema harness
# --------------------------------------------------------------------------- #
def _attach_schemas(engine: Engine) -> None:
    @event.listens_for(engine, "connect")
    def _attach(dbapi_connection: Any, _record: Any) -> None:  # pragma: no cover - sqlite hook
        dbapi_connection.execute("ATTACH DATABASE ':memory:' AS hydro")
        dbapi_connection.execute("ATTACH DATABASE ':memory:' AS ops")
        dbapi_connection.execute("ATTACH DATABASE ':memory:' AS map")
        dbapi_connection.execute("ATTACH DATABASE ':memory:' AS met")
        # #1442: the discovery aggregate restores river_network_version_id from
        # the authority table, so `core` must be reachable on this connection too.
        dbapi_connection.execute("ATTACH DATABASE ':memory:' AS core")


def _create_hydro_tables(connection: Any) -> None:
    # Expanded catalog: the historical text-shaped table stays separate from
    # the canonical key/enum shape. SQLite represents enum values as TEXT.
    connection.execute(
        text(
            """
            CREATE TABLE hydro.hydro_run (
                run_id TEXT PRIMARY KEY,
                run_key INTEGER,
                timeseries_store TEXT NOT NULL DEFAULT 'narrow',
                run_type TEXT NOT NULL,
                scenario_id TEXT,
                model_id TEXT,
                basin_version_id TEXT,
                forcing_version_id TEXT,
                source_id TEXT,
                cycle_time DATETIME,
                start_time DATETIME,
                end_time DATETIME,
                status TEXT NOT NULL,
                run_manifest_uri TEXT NOT NULL,
                output_uri TEXT
            )
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE TABLE hydro.river_timeseries_legacy (
                run_id TEXT NOT NULL,
                basin_version_id TEXT,
                river_network_version_id TEXT NOT NULL,
                river_segment_id TEXT NOT NULL,
                valid_time DATETIME NOT NULL,
                variable TEXT NOT NULL,
                value REAL NOT NULL,
                unit TEXT,
                quality_flag TEXT DEFAULT 'ok',
                run_key INTEGER,
                basin_version_key INTEGER,
                river_network_version_key INTEGER,
                river_segment_key INTEGER,
                variable_e TEXT,
                unit_e TEXT,
                quality_flag_e TEXT,
                PRIMARY KEY (run_id, river_network_version_id, river_segment_id, variable, valid_time)
            )
            """
        )
    )
    connection.execute(text("""
        CREATE TABLE hydro.river_timeseries (
            run_key INTEGER NOT NULL, basin_version_key INTEGER NOT NULL,
            river_network_version_key INTEGER NOT NULL, river_segment_key INTEGER NOT NULL,
            valid_time DATETIME NOT NULL, lead_time_hours INTEGER,
            variable_e TEXT NOT NULL, value REAL NOT NULL,
            unit_e TEXT NOT NULL, quality_flag_e TEXT NOT NULL,
            PRIMARY KEY (run_key, river_segment_key, variable_e, valid_time)
        )
    """))
    connection.execute(
        text(
            """
            CREATE TABLE core.river_network_version (
                river_network_version_id TEXT PRIMARY KEY,
                river_network_version_key INTEGER UNIQUE
            )
            """
        )
    )


def _create_tile_layer_table(connection: Any) -> None:
    # Mirrors db/migrations/000008_map.sql map.tile_layer (sqlite-compatible types).
    connection.execute(
        text(
            """
            CREATE TABLE map.tile_layer (
                layer_id TEXT PRIMARY KEY,
                layer_type TEXT NOT NULL,
                source_run_id TEXT,
                source_product_id TEXT,
                source_version TEXT,
                variable TEXT,
                valid_time DATETIME,
                tile_format TEXT NOT NULL,
                tile_uri_template TEXT NOT NULL,
                maplibre_source_layer TEXT,
                property_schema_version TEXT,
                property_schema_json TEXT,
                cache_version TEXT,
                fallback_available BOOLEAN NOT NULL DEFAULT 0,
                release_blocking BOOLEAN NOT NULL DEFAULT 0,
                min_zoom INTEGER NOT NULL DEFAULT 0,
                max_zoom INTEGER NOT NULL DEFAULT 14,
                style_json TEXT,
                published_flag BOOLEAN NOT NULL DEFAULT 0,
                publish_time DATETIME,
                created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
    )


def _create_forcing_version_table(connection: Any) -> None:
    connection.execute(
        text(
            """
            CREATE TABLE met.forcing_version (
                forcing_version_id TEXT PRIMARY KEY,
                model_id TEXT,
                source_id TEXT,
                cycle_time DATETIME,
                start_time DATETIME,
                end_time DATETIME,
                station_count INTEGER,
                forcing_package_uri TEXT,
                checksum TEXT,
                lineage_json TEXT
            )
            """
        )
    )


@contextmanager
def _store(
    *,
    create_hydro: bool = True,
    create_tile_layer: bool = True,
    create_met: bool = False,
) -> Iterator[Session]:
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    _attach_schemas(engine)
    with engine.begin() as connection:
        if create_hydro:
            _create_hydro_tables(connection)
        if create_tile_layer:
            _create_tile_layer_table(connection)
        if create_met:
            _create_forcing_version_table(connection)
    session = Session(engine)
    try:
        yield session
    finally:
        session.close()


def _publisher(
    tmp_path: Any,
    *,
    database_url: str | None = None,
    published_artifact_root: Any | None = None,
    object_store_copyback_root: Any | None = None,
    object_store_prefix: str = "",
) -> TilePublisher:
    return TilePublisher(
        workspace_root=tmp_path / "workspace",
        object_store_root=tmp_path / "object-store",
        object_store_prefix=object_store_prefix,
        database_url=database_url,
        published_artifact_root=published_artifact_root,
        published_artifact_uri_prefix="published://",
        object_store_copyback_root=object_store_copyback_root,
    )


_SURROGATE_KEYS: dict[str, int] = {}


def _surrogate_key(kind: str, value: str | None) -> int | None:
    """A stable integer surrogate for one text identity in the sqlite harness.

    Production allocates these with ``GENERATED ALWAYS AS IDENTITY`` (000050);
    the harness only needs the property the queries rely on — same text, same
    key, distinct texts, distinct keys — so a process-wide registry is enough
    and keeps the fixtures readable. ``None`` in, ``None`` out: a nullable text
    identity must not silently acquire a key.
    """
    if value is None:
        return None
    return _SURROGATE_KEYS.setdefault(f"{kind}:{value}", len(_SURROGATE_KEYS) + 1)


def _insert_run(
    session: Session,
    *,
    run_id: str,
    source_id: str = SOURCE_ID,
    status: str = "parsed",
    run_type: str = "forecast",
    model_id: str | None = "model-1",
    basin_version_id: str | None = "basin-1",
    forcing_version_id: str | None = "forcing-1",
    river_network_version_id: str | None = "rivnet-1",
    output_uri: str | None = "published://tiles/hydro",
    run_manifest_uri: str = "published://tiles/hydro/manifest.json",
    segments: int = 3,
    insert_run_row: bool = True,
) -> None:
    """Seed one hydro_run plus its q_down river_timeseries rows.

    ``insert_run_row=False`` adds river_timeseries for an additional
    river_network_version_id without re-inserting the (PK) hydro_run row, so a
    single run can span multiple river networks (F2).
    """
    if insert_run_row:
        session.execute(
            text(
                """
                INSERT INTO hydro.hydro_run (
                    run_id, run_key, run_type, scenario_id, model_id, basin_version_id,
                    forcing_version_id, source_id, cycle_time, start_time, end_time,
                    status, run_manifest_uri, output_uri
                ) VALUES (
                    :run_id, :run_key, :run_type, 'scn', :model_id, :basin_version_id,
                    :forcing_version_id, :source_id, :cycle_time, :cycle_time, :cycle_time,
                    :status, :run_manifest_uri, :output_uri
                )
                """
            ),
            {
                "run_id": run_id,
                "run_key": _surrogate_key("run", run_id),
                "run_type": run_type,
                "model_id": model_id,
                "basin_version_id": basin_version_id,
                "forcing_version_id": forcing_version_id,
                "source_id": source_id,
                "cycle_time": CYCLE_TIME,
                "status": status,
                "run_manifest_uri": run_manifest_uri,
                "output_uri": output_uri,
            },
        )
    if river_network_version_id is not None:
        session.execute(
            text(
                """
                INSERT OR IGNORE INTO core.river_network_version (
                    river_network_version_id, river_network_version_key
                ) VALUES (:river_network_version_id, :river_network_version_key)
                """
            ),
            {
                "river_network_version_id": river_network_version_id,
                "river_network_version_key": _surrogate_key("network", river_network_version_id),
            },
        )
    for index in range(segments):
        segment_id = f"seg-{index}"
        session.execute(
            text(
                """
                INSERT INTO hydro.river_timeseries (
                    valid_time, value,
                    run_key, basin_version_key, river_network_version_key, river_segment_key,
                    variable_e, unit_e, quality_flag_e
                ) VALUES (
                    :valid_time, :value,
                    :run_key, :basin_version_key, :river_network_version_key, :river_segment_key,
                    'q_down', 'm3/s', 'ok'
                )
                """
            ),
            {
                "run_id": run_id,
                "basin_version_id": basin_version_id,
                "river_network_version_id": river_network_version_id,
                "segment": segment_id,
                "valid_time": CYCLE_TIME,
                "value": float(index + 1),
                "run_key": _surrogate_key("run", run_id),
                "basin_version_key": _surrogate_key("basin", basin_version_id),
                "river_network_version_key": _surrogate_key("network", river_network_version_id),
                # The segment key is unique per (network, segment) pair, exactly
                # like core.river_segment's own primary key.
                "river_segment_key": _surrogate_key("segment", f"{river_network_version_id}::{segment_id}"),
            },
        )
    session.commit()


def _layer_id(run_id: str, network: str = "rivnet-1") -> str:
    return f"q_down_{run_id}_{network}"


def _seed_run_products(publisher: TilePublisher, run_id: str) -> None:
    publisher.object_store.write_bytes_atomic(
        f"runs/{run_id}/input/manifest.json",
        json.dumps({"run_id": run_id, "run": "manifest"}).encode("utf-8"),
    )
    publisher.object_store.write_bytes_atomic(f"runs/{run_id}/output/q.rivqdown.csv", b"seg,q\n1,2\n")
    publisher.object_store.write_bytes_atomic(f"runs/{run_id}/logs/shud_stdout.log", b"ok\n")


FORCING_KEY = "forcing/gfs/2024060112/basin-1/model-1"


def _seed_forcing_package(
    publisher: TilePublisher,
    session: Session,
    *,
    forcing_version_id: str = "forcing-1",
    package_key: str = FORCING_KEY,
    package_uri: str | None = None,
    checksum: str | None = None,
    lineage_checksum: str | None = None,
    lineage_json: Any | None = None,
    write_manifest: bool = True,
    write_output: bool = True,
    manifest_payload: dict[str, Any] | None = None,
) -> tuple[str, bytes]:
    output_key = f"{package_key}/forcing.tsd.forc"
    payload = manifest_payload or {
        "forcing_version_id": forcing_version_id,
        "files": [{"role": "tsd_forc", "uri": output_key}],
    }
    manifest_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    manifest_checksum = sha256(manifest_bytes).hexdigest()
    if write_output:
        publisher.object_store.write_bytes_atomic(output_key, b"forcing-bytes\n")
    if write_manifest:
        publisher.object_store.write_bytes_atomic(f"{package_key}/forcing_package.json", manifest_bytes)
    lineage = (
        lineage_json
        if lineage_json is not None
        else {
            "forcing_package_manifest_uri": f"{package_key}/forcing_package.json",
            "forcing_package_manifest_checksum": lineage_checksum or manifest_checksum,
            "output_files": payload["files"],
        }
    )
    session.execute(
        text(
            """
            INSERT INTO met.forcing_version (
                forcing_version_id, model_id, source_id, cycle_time, start_time, end_time,
                station_count, forcing_package_uri, checksum, lineage_json
            ) VALUES (
                :forcing_version_id, 'model-1', :source_id, :cycle_time, :cycle_time, :cycle_time,
                1, :forcing_package_uri, :checksum, :lineage_json
            )
            """
        ),
        {
            "forcing_version_id": forcing_version_id,
            "source_id": SOURCE_ID,
            "cycle_time": CYCLE_TIME,
            "forcing_package_uri": package_uri if package_uri is not None else f"{package_key}/",
            "checksum": manifest_checksum if checksum is None else checksum,
            "lineage_json": lineage if isinstance(lineage, str) else json.dumps(lineage),
        },
    )
    session.commit()
    return manifest_checksum, manifest_bytes


def _assert_no_qdown_display_advance(publisher: TilePublisher, cycle_id: str = CYCLE_ID) -> None:
    assert not publisher.object_store.exists(f"tiles/hydro/{cycle_id}/q-down/manifest.json")
    assert not publisher.object_store.exists(f"tiles/hydro/{cycle_id}/q-down/run-a/rivnet-1/manifest.json")


def _assert_copyback_publish_error(
    publisher: TilePublisher,
    *,
    expected_code: str,
    session_run_id: str = "run-a",
    seed_forcing: bool = True,
    forcing_options: dict[str, Any] | None = None,
) -> PublishError:
    with _store(create_met=seed_forcing) as session:
        _insert_run(session, run_id=session_run_id, segments=3)
        if seed_forcing:
            _seed_forcing_package(publisher, session, **(forcing_options or {}))

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

        assert not session.execute(text("SELECT 1 FROM map.tile_layer")).first()

    assert error.value.error_code == expected_code
    return error.value


def test_parse_forcing_lineage_accepts_raw_dict_without_aliasing() -> None:
    raw = {"forcing_package_manifest_checksum": "abc", "output_files": [{"uri": "forcing/file"}]}

    parsed = _parse_forcing_lineage(raw)

    assert parsed == raw
    assert parsed is not raw


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_parse_forcing_lineage_empty_values_return_empty_dict(raw: Any) -> None:
    assert _parse_forcing_lineage(raw) == {}


def test_parse_forcing_lineage_valid_json_string_dict() -> None:
    assert _parse_forcing_lineage('{"output_files":[{"uri":"forcing/file"}]}') == {
        "output_files": [{"uri": "forcing/file"}]
    }


@pytest.mark.parametrize("raw", ["[1, 2, 3]", '"not-a-dict"'])
def test_parse_forcing_lineage_json_non_dict_returns_empty_dict(raw: str) -> None:
    assert _parse_forcing_lineage(raw) == {}


def test_parse_forcing_lineage_malformed_json_records_stable_parse_error() -> None:
    assert _parse_forcing_lineage('{"output_files":') == {"_parse_error": "invalid_json"}


# --------------------------------------------------------------------------- #
# Scenario 1: q_down publish success
# --------------------------------------------------------------------------- #
def test_publish_qdown_success_publishes_one_layer_per_run(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store() as session:
        _insert_run(session, run_id="run-a", segments=3)
        _insert_run(session, run_id="run-b", segments=2)

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert isinstance(result, PublishResult)
    assert result.status == "published"
    assert result.cycle_id == CYCLE_ID
    assert len(result.layers) == 2

    layer_ids = {layer["layer_id"] for layer in result.layers}
    assert layer_ids == {_layer_id("run-a"), _layer_id("run-b")}
    for layer in result.layers:
        assert layer["layer_type"] == "q_down_timeseries"

    # artifacts: manifest + log per run x network (network segment embedded in id).
    artifact_ids = {artifact["artifact_id"] for artifact in result.artifacts}
    assert "q_down_manifest_run-a_rivnet-1" in artifact_ids
    assert "q_down_log_run-a_rivnet-1" in artifact_ids
    assert "q_down_manifest_run-b_rivnet-1" in artifact_ids
    assert "q_down_log_run-b_rivnet-1" in artifact_ids

    # cycle manifest physically written to the object store.
    manifest_key = f"tiles/hydro/{CYCLE_ID}/q-down/manifest.json"
    assert publisher.object_store.exists(manifest_key)
    manifest = json.loads(publisher.object_store.read_bytes(manifest_key))
    assert manifest["published_basins"] == 2
    assert manifest["published_products"] == 2
    assert sorted(manifest["source_run_ids"]) == ["run-a", "run-b"]

    # per-run x network manifest also present under the network segment.
    assert publisher.object_store.exists(
        f"tiles/hydro/{CYCLE_ID}/q-down/run-a/rivnet-1/manifest.json"
    )


def test_publish_qdown_mirrors_artifacts_to_published_root(tmp_path: Any) -> None:
    published_root = tmp_path / "published"
    publisher = _publisher(tmp_path, published_artifact_root=published_root)
    with _store() as session:
        _insert_run(session, run_id="run-a", segments=3)

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

    manifest_key = f"tiles/hydro/{CYCLE_ID}/q-down/manifest.json"
    run_manifest_key = f"tiles/hydro/{CYCLE_ID}/q-down/run-a/rivnet-1/manifest.json"
    log_key = f"tiles/hydro/{CYCLE_ID}/q-down/run-a/rivnet-1/publish.log.json"

    assert publisher.object_store.exists(manifest_key)
    assert (published_root / manifest_key).is_file()
    assert (published_root / run_manifest_key).is_file()
    assert (published_root / log_key).is_file()

    artifact_uris = {artifact["uri"] for artifact in result.artifacts}
    assert f"published://{run_manifest_key}" in artifact_uris
    assert f"published://{log_key}" in artifact_uris


def test_publish_qdown_copybacks_complete_run_products_to_shared_object_store(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _checksum, forcing_manifest_bytes = _seed_forcing_package(publisher, session)

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert json.loads((copyback_root / "runs/run-a/input/manifest.json").read_text(encoding="utf-8")) == {
        "run": "manifest",
        "run_id": "run-a",
    }
    assert (copyback_root / "runs/run-a/output/q.rivqdown.csv").read_bytes() == b"seg,q\n1,2\n"
    assert (copyback_root / "runs/run-a/logs/shud_stdout.log").read_bytes() == b"ok\n"
    assert (copyback_root / f"{FORCING_KEY}/forcing_package.json").read_bytes() == forcing_manifest_bytes
    assert (copyback_root / f"{FORCING_KEY}/forcing.tsd.forc").read_bytes() == b"forcing-bytes\n"
    assert oct((copyback_root / "runs/run-a").stat().st_mode & 0o777) == "0o755"
    assert oct((copyback_root / "runs/run-a/output/q.rivqdown.csv").stat().st_mode & 0o777) == "0o644"
    assert oct((copyback_root / FORCING_KEY).stat().st_mode & 0o777) == "0o755"
    assert oct((copyback_root / f"{FORCING_KEY}/forcing_package.json").stat().st_mode & 0o777) == "0o644"

    copyback = result.lineage["object_store_copyback"]
    assert copyback["status"] == "copied"
    assert copyback["run_ids"] == ["run-a"]
    run_byte_count = (
        len(json.dumps({"run_id": "run-a", "run": "manifest"}).encode("utf-8"))
        + len(b"seg,q\n1,2\n")
        + len(b"ok\n")
    )
    forcing_byte_count = len(forcing_manifest_bytes) + len(b"forcing-bytes\n")
    assert copyback["file_count"] == 5
    assert copyback["byte_count"] == run_byte_count + forcing_byte_count
    assert copyback["runs"] == [
        {
            "run_id": "run-a",
            "object_key": "runs/run-a",
            "file_count": 3,
            "byte_count": run_byte_count,
        }
    ]
    assert copyback["forcing_packages"] == [
        {
            "object_key": FORCING_KEY,
            "run_ids": ["run-a"],
            "forcing_version_ids": ["forcing-1"],
            "file_count": 2,
            "byte_count": forcing_byte_count,
        }
    ]


def test_publish_qdown_copyback_accepts_s3_prefix_package_and_manifest_file_uris(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(
        tmp_path,
        object_store_copyback_root=copyback_root,
        object_store_prefix="s3://bucket/prod",
    )
    _seed_run_products(publisher, "run-a")
    output_key = f"{FORCING_KEY}/forcing.tsd.forc"
    manifest_payload = {
        "forcing_version_id": "forcing-1",
        "files": [{"role": "tsd_forc", "uri": publisher.object_store.uri_for_key(output_key)}],
    }

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _checksum, manifest_bytes = _seed_forcing_package(
            publisher,
            session,
            package_uri=publisher.object_store.uri_for_key(FORCING_KEY),
            manifest_payload=manifest_payload,
        )

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

    copyback = result.lineage["object_store_copyback"]
    assert copyback["forcing_packages"][0]["object_key"] == FORCING_KEY
    assert (copyback_root / f"{FORCING_KEY}/forcing_package.json").read_bytes() == manifest_bytes
    assert (copyback_root / output_key).read_bytes() == b"forcing-bytes\n"


def test_publish_qdown_copyback_missing_run_products_fails_publish(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_SOURCE_MISSING"


def test_publish_qdown_copyback_empty_run_products_fails_before_publish_success(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")
    (Path(publisher.object_store.root) / "runs/run-a").mkdir(parents=True)

    error = _assert_copyback_publish_error(publisher, expected_code="OBJECT_STORE_COPYBACK_FAILED")

    assert error.details["run_id"] == "run-a"
    assert error.details["object_key"] == "runs/run-a"
    assert error.details["copyback_root"] == str((tmp_path / "shared-object-store").resolve())
    assert error.details["object_store_root"] == str(Path(publisher.object_store.root).resolve())
    assert not (tmp_path / "shared-object-store/runs/run-a").exists()


@pytest.mark.parametrize(
    ("seed_keys", "expected_detail"),
    [
        (
            [
                ("runs/run-a/input/manifest.json", b'{"run_id": "run-a"}'),
            ],
            "output",
        ),
        (
            [
                ("runs/run-a/input/manifest.json", b'{"run_id": "run-a"}'),
                ("runs/run-a/output/q.rivqdown.csv", b"seg,q\n1,2\n"),
            ],
            "logs",
        ),
    ],
)
def test_publish_qdown_copyback_requires_manifest_output_and_logs(
    tmp_path: Any,
    seed_keys: list[tuple[str, bytes]],
    expected_detail: str,
) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")
    for key, content in seed_keys:
        publisher.object_store.write_bytes_atomic(key, content)

    error = _assert_copyback_publish_error(publisher, expected_code="OBJECT_STORE_COPYBACK_FAILED")

    assert expected_detail in error.details["error"]
    assert not (tmp_path / "shared-object-store/runs/run-a").exists()


def test_publish_qdown_copyback_manifest_without_run_id_is_allowed(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    publisher.object_store.write_bytes_atomic("runs/run-a/input/manifest.json", b'{"run": "manifest"}')
    publisher.object_store.write_bytes_atomic("runs/run-a/output/q.rivqdown.csv", b"seg,q\n1,2\n")
    publisher.object_store.write_bytes_atomic("runs/run-a/logs/shud_stdout.log", b"ok\n")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert result.lineage["object_store_copyback"]["status"] == "copied"
    assert (copyback_root / "runs/run-a/input/manifest.json").read_bytes() == b'{"run": "manifest"}'


def test_publish_qdown_copyback_manifest_run_id_mismatch_fails(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")
    publisher.object_store.write_bytes_atomic("runs/run-a/input/manifest.json", b'{"run_id": "other-run"}')
    publisher.object_store.write_bytes_atomic("runs/run-a/output/q.rivqdown.csv", b"seg,q\n1,2\n")
    publisher.object_store.write_bytes_atomic("runs/run-a/logs/shud_stdout.log", b"ok\n")

    error = _assert_copyback_publish_error(publisher, expected_code="OBJECT_STORE_COPYBACK_FAILED")

    assert "does not match" in error.details["error"]


def test_publish_qdown_copyback_replaces_stale_target_tree(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    stale_file = copyback_root / "runs/run-a/output/old-file.csv"
    stale_file.parent.mkdir(parents=True)
    stale_file.write_text("stale\n", encoding="utf-8")
    stale_log = copyback_root / "runs/run-a/logs/old.log"
    stale_log.parent.mkdir(parents=True, exist_ok=True)
    stale_log.write_text("old\n", encoding="utf-8")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)

        publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert not stale_file.exists()
    assert not stale_log.exists()
    copied_files = sorted(
        path.relative_to(copyback_root / "runs/run-a").as_posix()
        for path in (copyback_root / "runs/run-a").rglob("*")
        if path.is_file()
    )
    assert copied_files == [
        "input/manifest.json",
        "logs/shud_stdout.log",
        "output/q.rivqdown.csv",
    ]


def test_publish_qdown_copyback_rolls_back_run_tree_when_later_forcing_copy_fails(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    old_manifest = copyback_root / "runs/run-a/input/manifest.json"
    old_manifest.parent.mkdir(parents=True)
    old_manifest.write_bytes(b'{"run_id":"run-a","old":true}\n')
    old_output = copyback_root / "runs/run-a/output/q.rivqdown.csv"
    old_output.parent.mkdir(parents=True)
    old_output.write_bytes(b"old\n")
    original_write = type(publisher.object_store).write_bytes_atomic

    def fail_forcing_target_write(self: Any, key_or_uri: str, content: bytes) -> str:
        if self.root == copyback_root.resolve() and str(key_or_uri).startswith("forcing/"):
            raise ObjectStoreError(f"forcing target write blocked for {key_or_uri}")
        return original_write(self, key_or_uri, content)

    monkeypatch.setattr("packages.common.object_store.LocalObjectStore.write_bytes_atomic", fail_forcing_target_write)

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["object_key"] == FORCING_KEY
    assert old_manifest.read_bytes() == b'{"run_id":"run-a","old":true}\n'
    assert old_output.read_bytes() == b"old\n"
    assert not (copyback_root / "runs/run-a/logs/shud_stdout.log").exists()
    assert not (copyback_root / FORCING_KEY).exists()
    assert not (copyback_root / f"{FORCING_KEY}/forcing_package.json").exists()
    _assert_no_qdown_display_advance(publisher)


def test_publish_qdown_copyback_revalidates_copied_forcing_package_before_success(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    original_validate = publisher._validate_forcing_source_tree
    source_validation_calls = 0

    def mutate_after_copy_source_validation(ref: Any, source_tree: Any, store: Any) -> None:
        nonlocal source_validation_calls
        original_validate(ref, source_tree, store)
        if store.root == publisher.object_store.root and ref.object_key == FORCING_KEY:
            source_validation_calls += 1
            if source_validation_calls == 2:
                publisher.object_store.write_bytes_atomic(
                    f"{FORCING_KEY}/forcing_package.json",
                    b'{"tampered":true}',
                )

    monkeypatch.setattr(publisher, "_validate_forcing_source_tree", mutate_after_copy_source_validation)

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["object_key"] == FORCING_KEY
    assert "checksum mismatch" in error.value.details["error"]
    assert source_validation_calls == 2
    assert not (copyback_root / "runs/run-a").exists()
    assert not (copyback_root / FORCING_KEY).exists()
    _assert_no_qdown_display_advance(publisher)


def test_publish_qdown_copyback_rejects_file_grown_after_scan_before_copy_read(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    publisher.object_store.write_bytes_atomic("runs/run-a/output/q.rivqdown.csv", b"x" * 255)
    monkeypatch.setattr("services.tile_publisher.publisher._COPYBACK_MAX_FILE_BYTES", 256)
    original_read_limited = type(publisher.object_store).read_bytes_limited
    grew_file = False

    def grow_before_copy_read(self: Any, key_or_uri: str, *, max_bytes: int) -> bytes:
        nonlocal grew_file
        if (
            self.root == publisher.object_store.root
            and key_or_uri == "runs/run-a/output/q.rivqdown.csv"
            and not grew_file
        ):
            grew_file = True
            publisher.object_store.write_bytes_atomic(key_or_uri, b"x" * 257)
        return original_read_limited(self, key_or_uri, max_bytes=max_bytes)

    monkeypatch.setattr("packages.common.object_store.LocalObjectStore.read_bytes_limited", grow_before_copy_read)

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["object_key"] == "runs/run-a"
    assert "exceeds read limit" in error.value.details["error"]
    assert grew_file is True
    assert not (copyback_root / "runs/run-a").exists()
    assert not (copyback_root / "forcing").exists()
    _assert_no_qdown_display_advance(publisher)


def test_publish_qdown_copyback_rejects_over_limit_source_tree_before_target_promotion(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    monkeypatch.setattr("services.tile_publisher.publisher._COPYBACK_MAX_TOTAL_BYTES", 1)

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert "maximum total bytes limit" in error.value.details["error"]
    assert not (copyback_root / "runs/run-a").exists()
    assert not (copyback_root / "forcing").exists()
    _assert_no_qdown_display_advance(publisher)


def test_publish_qdown_copyback_rejects_single_file_over_per_file_limit_before_target_promotion(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    publisher.object_store.write_bytes_atomic("runs/run-a/output/large.bin", b"x" * 41)
    monkeypatch.setattr("services.tile_publisher.publisher._COPYBACK_MAX_FILE_BYTES", 40)

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["object_key"] == "runs/run-a"
    assert "maximum file bytes limit" in error.value.details["error"]
    assert not (copyback_root / "runs/run-a").exists()
    assert not (copyback_root / "forcing").exists()
    _assert_no_qdown_display_advance(publisher)


def test_publish_qdown_copyback_cleanup_failure_blocks_publish_and_rolls_back(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    old_manifest = copyback_root / "runs/run-a/input/manifest.json"
    old_manifest.parent.mkdir(parents=True)
    old_manifest.write_bytes(b'{"run_id":"run-a","old":true}\n')
    old_output = copyback_root / "runs/run-a/output/q.rivqdown.csv"
    old_output.parent.mkdir(parents=True)
    old_output.write_bytes(b"old\n")
    publisher_module = __import__("services.tile_publisher.publisher", fromlist=["rmtree_no_follow"])
    original_rmtree = publisher_module.rmtree_no_follow

    def fail_backup_cleanup(
        path: Path,
        *,
        containment_root: Path | None = None,
        missing_ok: bool = False,
    ) -> None:
        if ".copyback-backup." in Path(path).name:
            raise OSError("backup cleanup blocked")
        original_rmtree(path, containment_root=containment_root, missing_ok=missing_ok)

    monkeypatch.setattr(publisher_module, "rmtree_no_follow", fail_backup_cleanup)

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert "backup cleanup blocked" in error.value.details["error"]
    assert old_manifest.read_bytes() == b'{"run_id":"run-a","old":true}\n'
    assert old_output.read_bytes() == b"old\n"
    assert not (copyback_root / "runs/run-a/logs/shud_stdout.log").exists()
    assert not (copyback_root / FORCING_KEY).exists()
    _assert_no_qdown_display_advance(publisher)


def test_publish_qdown_copyback_partial_backup_cleanup_failure_restores_all_targets(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    published_root = tmp_path / "published"
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(
        tmp_path,
        published_artifact_root=published_root,
        object_store_copyback_root=copyback_root,
    )
    _seed_run_products(publisher, "run-a")
    _seed_run_products(publisher, "run-b")
    old_manifest_a = copyback_root / "runs/run-a/input/manifest.json"
    old_output_a = copyback_root / "runs/run-a/output/q.rivqdown.csv"
    old_manifest_b = copyback_root / "runs/run-b/input/manifest.json"
    old_output_b = copyback_root / "runs/run-b/output/q.rivqdown.csv"
    old_manifest_a.parent.mkdir(parents=True)
    old_output_a.parent.mkdir(parents=True)
    old_manifest_b.parent.mkdir(parents=True)
    old_output_b.parent.mkdir(parents=True)
    old_manifest_a.write_bytes(b'{"run_id":"run-a","old":true}\n')
    old_output_a.write_bytes(b"old-a\n")
    old_manifest_b.write_bytes(b'{"run_id":"run-b","old":true}\n')
    old_output_b.write_bytes(b"old-b\n")
    publisher_module = __import__("services.tile_publisher.publisher", fromlist=["rmtree_no_follow"])
    original_rmtree = publisher_module.rmtree_no_follow
    backup_cleanup_calls = 0

    def fail_second_backup_cleanup(
        path: Path,
        *,
        containment_root: Path | None = None,
        missing_ok: bool = False,
    ) -> None:
        nonlocal backup_cleanup_calls
        if ".copyback-backup." in Path(path).name:
            backup_cleanup_calls += 1
            if backup_cleanup_calls == 2:
                raise OSError("second backup cleanup blocked")
        original_rmtree(path, containment_root=containment_root, missing_ok=missing_ok)

    monkeypatch.setattr(publisher_module, "rmtree_no_follow", fail_second_backup_cleanup)

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _insert_run(session, run_id="run-b", segments=2)
        _seed_forcing_package(publisher, session)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert "second backup cleanup blocked" in error.value.details["error"]
    assert backup_cleanup_calls >= 2
    assert old_manifest_a.read_bytes() == b'{"run_id":"run-a","old":true}\n'
    assert old_output_a.read_bytes() == b"old-a\n"
    assert old_manifest_b.read_bytes() == b'{"run_id":"run-b","old":true}\n'
    assert old_output_b.read_bytes() == b"old-b\n"
    assert not (copyback_root / "runs/run-a/logs/shud_stdout.log").exists()
    assert not (copyback_root / "runs/run-b/logs/shud_stdout.log").exists()
    assert not (copyback_root / FORCING_KEY).exists()
    assert not list(copyback_root.rglob("*.copyback*"))
    _assert_no_qdown_display_advance(publisher)
    assert not (published_root / f"tiles/hydro/{CYCLE_ID}/q-down/manifest.json").exists()


def test_publish_qdown_copyback_rollback_clone_cleanup_failure_after_commit_does_not_roll_back(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    _seed_run_products(publisher, "run-b")
    old_manifest_a = copyback_root / "runs/run-a/input/manifest.json"
    old_output_a = copyback_root / "runs/run-a/output/q.rivqdown.csv"
    old_manifest_b = copyback_root / "runs/run-b/input/manifest.json"
    old_output_b = copyback_root / "runs/run-b/output/q.rivqdown.csv"
    old_manifest_a.parent.mkdir(parents=True)
    old_output_a.parent.mkdir(parents=True)
    old_manifest_b.parent.mkdir(parents=True)
    old_output_b.parent.mkdir(parents=True)
    old_manifest_a.write_bytes(b'{"run_id":"run-a","old":true}\n')
    old_output_a.write_bytes(b"old-a\n")
    old_manifest_b.write_bytes(b'{"run_id":"run-b","old":true}\n')
    old_output_b.write_bytes(b"old-b\n")
    publisher_module = __import__("services.tile_publisher.publisher", fromlist=["rmtree_no_follow"])
    original_rmtree = publisher_module.rmtree_no_follow
    rollback_cleanup_paths: list[Path] = []

    def fail_second_rollback_clone_cleanup(
        path: Path,
        *,
        containment_root: Path | None = None,
        missing_ok: bool = False,
    ) -> None:
        if ".copyback-rollback." in Path(path).name:
            rollback_cleanup_paths.append(Path(path))
            if len(rollback_cleanup_paths) == 2:
                raise OSError("second rollback clone cleanup blocked")
        original_rmtree(path, containment_root=containment_root, missing_ok=missing_ok)

    monkeypatch.setattr(publisher_module, "rmtree_no_follow", fail_second_rollback_clone_cleanup)

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _insert_run(session, run_id="run-b", segments=2)
        _seed_forcing_package(publisher, session)

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert result.status == "published"
    assert len(rollback_cleanup_paths) == 2
    assert not rollback_cleanup_paths[0].exists()
    assert rollback_cleanup_paths[1].exists()
    assert json.loads(old_manifest_a.read_text(encoding="utf-8")) == {"run_id": "run-a", "run": "manifest"}
    assert old_output_a.read_bytes() == b"seg,q\n1,2\n"
    assert json.loads(old_manifest_b.read_text(encoding="utf-8")) == {"run_id": "run-b", "run": "manifest"}
    assert old_output_b.read_bytes() == b"seg,q\n1,2\n"
    assert (copyback_root / "runs/run-a/logs/shud_stdout.log").read_bytes() == b"ok\n"
    assert (copyback_root / "runs/run-b/logs/shud_stdout.log").read_bytes() == b"ok\n"
    assert (copyback_root / f"{FORCING_KEY}/forcing_package.json").is_file()
    assert publisher.object_store.exists(f"tiles/hydro/{CYCLE_ID}/q-down/manifest.json")


def test_replace_directory_tree_restores_previous_target_when_promotion_fails(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    root = tmp_path / "shared-object-store"
    target_dir = root / "runs/run-a"
    temp_dir = root / "runs/run-a.copyback.temp"
    (target_dir / "output").mkdir(parents=True)
    (target_dir / "output/old-file.csv").write_text("old\n", encoding="utf-8")
    (temp_dir / "output").mkdir(parents=True)
    (temp_dir / "output/new-file.csv").write_text("new\n", encoding="utf-8")
    original_replace = __import__("os").replace
    calls = 0

    def fail_temp_promotion(src: str, dst: str, *, src_dir_fd: int, dst_dir_fd: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("promotion blocked")
        original_replace(src, dst, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)

    monkeypatch.setattr("services.tile_publisher.publisher.os.replace", fail_temp_promotion)

    with pytest.raises(Exception, match="promotion blocked"):
        _replace_directory_tree_no_follow(temp_dir, target_dir, containment_root=root)

    assert (target_dir / "output/old-file.csv").read_text(encoding="utf-8") == "old\n"
    assert not (target_dir / "output/new-file.csv").exists()
    assert temp_dir.is_dir()


def test_publish_qdown_copyback_exact_root_validates_complete_run_tree(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "object-store")
    _seed_run_products(publisher, "run-a")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

    copyback = result.lineage["object_store_copyback"]
    assert copyback["status"] == "skipped"
    assert copyback["reason"] == "copyback_root_matches_object_store_root"
    assert copyback["root"] == str(Path(publisher.object_store.root).resolve())
    assert copyback["run_ids"] == ["run-a"]
    assert copyback["runs"] == [{"run_id": "run-a", "object_key": "runs/run-a"}]
    assert copyback["forcing_packages"] == [
        {"object_key": FORCING_KEY, "run_ids": ["run-a"], "forcing_version_ids": ["forcing-1"]}
    ]
    assert publisher.object_store.exists(f"tiles/hydro/{CYCLE_ID}/q-down/manifest.json")


def _inject_alias_identity(monkeypatch: pytest.MonkeyPatch, *roots: Path) -> None:
    """Make `roots` report one filesystem identity through the guards' probe.

    Patched on the publisher module namespace, which is where both same-root
    branches resolve the name -- patching `packages.common.safe_fs` instead
    would leave the production call points untouched. No portable, root-free
    construction produces two concurrently existing realpaths over one inode
    (see the honest limit in tests/test_safe_fs.py), so the alias is injected
    at this seam.
    """

    resolved = {root.resolve() for root in roots}
    real_probe = safe_fs_module.directory_identity_no_follow

    def probe(path: Path) -> tuple[int, int]:
        if Path(path).resolve() in resolved:
            return (0x1192, 0x1192)
        return real_probe(path)

    monkeypatch.setattr(publisher_module, "directory_identity_no_follow", probe)


def test_copyback_run_products_skips_alias_root_reporting_one_filesystem_identity(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Two distinct realpaths, one inode (#1192): under the pre-change resolved-
    # path string comparison this pair reads as two roots and the run products
    # get mirrored onto the alias.
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    copyback_root.mkdir()
    _inject_alias_identity(monkeypatch, Path(publisher.object_store.root), copyback_root)

    summary = publisher._copyback_run_products(["run-a"])

    assert summary == {
        "status": "skipped",
        "reason": "copyback_root_matches_object_store_root",
        "root": str(copyback_root.resolve()),
        "run_ids": ["run-a"],
    }
    assert list(copyback_root.iterdir()) == []


def test_copyback_qdown_products_skips_alias_root_reporting_one_filesystem_identity(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    _inject_alias_identity(monkeypatch, Path(publisher.object_store.root), copyback_root)

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

    copyback = result.lineage["object_store_copyback"]
    assert copyback["status"] == "skipped"
    assert copyback["reason"] == "copyback_root_matches_object_store_root"
    assert copyback["root"] == str(copyback_root.resolve())
    assert copyback["run_ids"] == ["run-a"]
    assert copyback["runs"] == [{"run_id": "run-a", "object_key": "runs/run-a"}]
    assert copyback["forcing_packages"] == [
        {"object_key": FORCING_KEY, "run_ids": ["run-a"], "forcing_version_ids": ["forcing-1"]}
    ]
    # `_prepare_copyback_root` creates the root before the guard runs; nothing
    # may have been written into it.
    assert list(copyback_root.iterdir()) == []


def _inject_probe_failure(monkeypatch: pytest.MonkeyPatch, target: Path) -> None:
    """Make the guards' probe fail for `target` only, on the publisher namespace.

    Only the copyback side fails, so a handler that blamed the wrong root -- or
    let the raw `OSError` escape into whatever generic handler is upstream --
    cannot pass by accident.
    """

    resolved = target.resolve()
    real_probe = safe_fs_module.directory_identity_no_follow

    def probe(path: Path) -> tuple[int, int]:
        if Path(path).resolve() == resolved:
            raise OSError("probe blocked")
        return real_probe(path)

    monkeypatch.setattr(publisher_module, "directory_identity_no_follow", probe)


def test_copyback_run_products_probe_failure_is_diagnosed_as_an_unsafe_staging_root(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # #1610: the same-root guard's own failure posture.  A bare OSError here
    # would escape `_copyback_run_products` and lose the copyback diagnosis.
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    copyback_root.mkdir()
    _inject_probe_failure(monkeypatch, copyback_root)

    with pytest.raises(PublishError) as error:
        publisher._copyback_run_products(["run-a"])

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["copyback_root"] == str(copyback_root)
    assert "probe blocked" in error.value.details["error"]
    assert list(copyback_root.iterdir()) == []


def test_copyback_qdown_products_probe_failure_is_diagnosed_as_an_unsafe_staging_root(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    _inject_probe_failure(monkeypatch, copyback_root)

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["copyback_root"] == str(copyback_root)
    assert "probe blocked" in error.value.details["error"]
    assert list(copyback_root.iterdir()) == []


def test_publish_qdown_copyback_exact_root_rejects_incomplete_run_tree(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "object-store")
    publisher.object_store.write_bytes_atomic("runs/run-a/input/manifest.json", b'{"run_id": "run-a"}')

    error = _assert_copyback_publish_error(publisher, expected_code="OBJECT_STORE_COPYBACK_FAILED")

    assert "output" in error.details["error"]
    _assert_no_qdown_display_advance(publisher)


@pytest.mark.parametrize(
    ("forcing_options", "expected_error"),
    [
        ({"write_manifest": False}, "manifest is missing"),
        ({"checksum": "0" * 64, "lineage_checksum": "0" * 64}, "checksum mismatch"),
        ({"write_output": False}, "output file is missing"),
    ],
)
def test_publish_qdown_copyback_exact_root_rejects_forcing_integrity_failure(
    tmp_path: Any,
    forcing_options: dict[str, Any],
    expected_error: str,
) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "object-store")
    _seed_run_products(publisher, "run-a")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session, **forcing_options)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["run_id"] == "run-a"
    assert error.value.details["forcing_version_id"] == "forcing-1"
    assert error.value.details["object_key"] == FORCING_KEY
    assert expected_error in error.value.details["error"]
    _assert_no_qdown_display_advance(publisher)


def test_publish_qdown_copyback_rejects_source_ancestor_symlink_before_target_create(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")
    object_store_root = Path(publisher.object_store.root)
    outside_runs = tmp_path / "outside-runs"
    outside_run = outside_runs / "run-a"
    (outside_run / "input").mkdir(parents=True)
    (outside_run / "output").mkdir()
    (outside_run / "logs").mkdir()
    (outside_run / "input/manifest.json").write_text('{"run_id": "run-a"}', encoding="utf-8")
    (outside_run / "output/q.rivqdown.csv").write_text("seg,q\n1,2\n", encoding="utf-8")
    (outside_run / "logs/shud_stdout.log").write_text("ok\n", encoding="utf-8")
    (object_store_root / "runs").symlink_to(outside_runs, target_is_directory=True)

    error = _assert_copyback_publish_error(publisher, expected_code="OBJECT_STORE_COPYBACK_FAILED")

    assert error.details["object_key"] == "runs/run-a"
    assert "symlink" in error.details["error"]
    assert not (tmp_path / "shared-object-store/runs/run-a").exists()


def test_publish_qdown_copyback_rejects_copyback_root_ancestor_symlink_before_target_create(
    tmp_path: Any,
) -> None:
    shared_parent = tmp_path / "shared-parent"
    shared_parent.mkdir()
    link_parent = tmp_path / "copyback-link"
    link_parent.symlink_to(shared_parent, target_is_directory=True)
    publisher = _publisher(tmp_path, object_store_copyback_root=link_parent / "shared-object-store")
    _seed_run_products(publisher, "run-a")

    error = _assert_copyback_publish_error(publisher, expected_code="OBJECT_STORE_COPYBACK_FAILED")

    assert "symlink" in error.details["error"]
    assert not (shared_parent / "shared-object-store/runs/run-a").exists()


@pytest.mark.parametrize(
    "copyback_root",
    [
        "object-store/copyback",
        "object-store/runs/run-a/copyback",
    ],
)
def test_publish_qdown_copyback_rejects_copyback_root_inside_object_store_before_target_create(
    tmp_path: Any,
    copyback_root: str,
) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / copyback_root)
    _seed_run_products(publisher, "run-a")

    error = _assert_copyback_publish_error(publisher, expected_code="OBJECT_STORE_COPYBACK_FAILED")

    assert error.details["reason"] == "copyback_root_object_store_root_overlap"
    assert not (tmp_path / "object-store/runs/run-a/copyback/runs/run-a").exists()


def test_publish_qdown_copyback_rejects_object_store_inside_copyback_root(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared"
    object_store_root = copyback_root / "object-store"
    publisher = TilePublisher(
        workspace_root=tmp_path / "workspace",
        object_store_root=object_store_root,
        object_store_prefix="",
        object_store_copyback_root=copyback_root,
    )
    _seed_run_products(publisher, "run-a")

    error = _assert_copyback_publish_error(publisher, expected_code="OBJECT_STORE_COPYBACK_FAILED")

    assert error.details["reason"] == "copyback_root_object_store_root_overlap"
    assert not (copyback_root / "runs/run-a").exists()


def test_publish_qdown_copyback_normalizes_source_read_object_store_error(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")
    _seed_run_products(publisher, "run-a")
    original_read_limited = type(publisher.object_store).read_bytes_limited

    def fail_read(self: Any, key_or_uri: str, *, max_bytes: int) -> bytes:
        if self.root == publisher.object_store.root and key_or_uri.startswith("runs/run-a/"):
            raise ObjectStoreError(f"read blocked for {key_or_uri}")
        return original_read_limited(self, key_or_uri, max_bytes=max_bytes)

    monkeypatch.setattr("packages.common.object_store.LocalObjectStore.read_bytes_limited", fail_read)

    error = _assert_copyback_publish_error(publisher, expected_code="OBJECT_STORE_COPYBACK_FAILED")

    assert error.details["run_id"] == "run-a"
    assert error.details["object_key"] == "runs/run-a"
    assert "read blocked" in error.details["error"]


def test_publish_qdown_copyback_normalizes_target_write_object_store_error(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    original_write = type(publisher.object_store).write_bytes_atomic

    def fail_write(self: Any, key_or_uri: str, content: bytes) -> str:
        if self.root == copyback_root.resolve():
            raise ObjectStoreError(f"write blocked for {key_or_uri}")
        return original_write(self, key_or_uri, content)

    monkeypatch.setattr("packages.common.object_store.LocalObjectStore.write_bytes_atomic", fail_write)

    error = _assert_copyback_publish_error(publisher, expected_code="OBJECT_STORE_COPYBACK_FAILED")

    assert error.details["run_id"] == "run-a"
    assert error.details["object_key"] == "runs/run-a"
    assert "write blocked" in error.details["error"]


def test_publish_qdown_copyback_normalizes_unsafe_run_id(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")

    error = _assert_copyback_publish_error(
        publisher,
        expected_code="OBJECT_STORE_COPYBACK_FAILED",
        session_run_id="bad/run",
    )

    assert error.details["run_id"] == "bad/run"
    assert "Unsafe run_id" in error.details["error"]


def test_publish_qdown_copyback_failure_does_not_advance_stable_display_artifacts(tmp_path: Any) -> None:
    published_root = tmp_path / "published"
    publisher = _publisher(
        tmp_path,
        published_artifact_root=published_root,
        object_store_copyback_root=tmp_path / "shared-object-store",
    )
    _seed_run_products(publisher, "run-a")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session)
        publisher._publish_qdown_from_database(session, CYCLE_ID)
        cycle_manifest_key = f"tiles/hydro/{CYCLE_ID}/q-down/manifest.json"
        previous_cycle_manifest = publisher.object_store.read_bytes(cycle_manifest_key)

        _insert_run(session, run_id="run-b", segments=2)
        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    run_b_manifest_key = f"tiles/hydro/{CYCLE_ID}/q-down/run-b/rivnet-1/manifest.json"
    assert error.value.error_code == "OBJECT_STORE_COPYBACK_SOURCE_MISSING"
    assert publisher.object_store.read_bytes(cycle_manifest_key) == previous_cycle_manifest
    assert json.loads(previous_cycle_manifest)["source_run_ids"] == ["run-a"]
    assert not publisher.object_store.exists(run_b_manifest_key)
    assert not (published_root / run_b_manifest_key).exists()
    assert json.loads((published_root / cycle_manifest_key).read_text(encoding="utf-8"))["source_run_ids"] == [
        "run-a"
    ]
    assert not (published_root / "forcing").exists()


def test_publish_qdown_copyback_deduplicates_shared_forcing_package(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    _seed_run_products(publisher, "run-b")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _insert_run(session, run_id="run-b", segments=2)
        _checksum, manifest_bytes = _seed_forcing_package(publisher, session)

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

    copyback = result.lineage["object_store_copyback"]
    assert len(copyback["runs"]) == 2
    assert copyback["forcing_packages"] == [
        {
            "object_key": FORCING_KEY,
            "run_ids": ["run-a", "run-b"],
            "forcing_version_ids": ["forcing-1"],
            "file_count": 2,
            "byte_count": len(manifest_bytes) + len(b"forcing-bytes\n"),
        }
    ]
    assert (copyback_root / f"{FORCING_KEY}/forcing_package.json").read_bytes() == manifest_bytes


def test_publish_qdown_copyback_deduplicates_copy_but_validates_sibling_forcing_refs(
    tmp_path: Any,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    _seed_run_products(publisher, "run-b")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3, forcing_version_id="forcing-1")
        _insert_run(session, run_id="run-b", segments=2, forcing_version_id="forcing-2")
        checksum, _manifest_bytes = _seed_forcing_package(publisher, session, forcing_version_id="forcing-1")
        _seed_forcing_package(
            publisher,
            session,
            forcing_version_id="forcing-2",
            write_manifest=False,
            write_output=False,
            checksum=checksum,
            lineage_checksum=checksum,
            lineage_json={
                "forcing_package_manifest_uri": f"{FORCING_KEY}/forcing_package.json",
                "forcing_package_manifest_checksum": checksum,
                "output_files": [{"role": "tsd_forc", "uri": f"{FORCING_KEY}/missing.tsd.forc"}],
            },
        )

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["run_id"] == "run-b"
    assert error.value.details["forcing_version_id"] == "forcing-2"
    assert error.value.details["object_key"] == FORCING_KEY
    assert "output file is missing" in error.value.details["error"]
    assert not (copyback_root / "runs/run-a").exists()
    assert not (copyback_root / "runs/run-b").exists()
    assert not (copyback_root / FORCING_KEY).exists()
    _assert_no_qdown_display_advance(publisher)


@pytest.mark.parametrize(
    ("create_met", "forcing_options", "missing_field"),
    [
        (False, {}, "forcing_version"),
        (True, {"package_uri": ""}, "forcing_package_uri"),
        (True, {"checksum": ""}, "checksum"),
    ],
)
def test_publish_qdown_copyback_missing_forcing_metadata_fails_before_artifact_advance(
    tmp_path: Any,
    create_met: bool,
    forcing_options: dict[str, Any],
    missing_field: str,
) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")
    _seed_run_products(publisher, "run-a")

    with _store(create_met=create_met) as session:
        _insert_run(session, run_id="run-a", segments=3)
        if create_met:
            _seed_forcing_package(publisher, session, **forcing_options)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["run_id"] == "run-a"
    assert error.value.details["forcing_version_id"] == "forcing-1"
    assert error.value.details["missing_field"] == missing_field
    assert not publisher.object_store.exists(f"tiles/hydro/{CYCLE_ID}/q-down/manifest.json")


@pytest.mark.parametrize(
    ("package_key", "mismatch_field"),
    [
        ("forcing/gfs/2026061400/basin-1/model-1", "cycle_time"),
        ("forcing/gfs/2024060112/basin-2/model-1", "basin_version_id"),
        ("forcing/ifs/2024060112/basin-1/model-1", "source_id"),
        ("forcing/gfs/2024060112/basin-1/model-2", "model_id"),
    ],
)
def test_publish_qdown_copyback_rejects_forcing_key_identity_mismatch_before_display_advance(
    tmp_path: Any,
    package_key: str,
    mismatch_field: str,
) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")
    _seed_run_products(publisher, "run-a")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session, package_key=package_key)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["run_id"] == "run-a"
    assert error.value.details["forcing_version_id"] == "forcing-1"
    assert error.value.details["object_key"] == package_key
    assert "identity does not match" in error.value.details["error"]
    assert mismatch_field in error.value.details["error"]
    _assert_no_qdown_display_advance(publisher)
    assert not (tmp_path / "shared-object-store/runs/run-a").exists()
    assert not (tmp_path / "shared-object-store/forcing").exists()


@pytest.mark.parametrize(
    ("forcing_options", "expected_error"),
    [
        ({"write_manifest": False}, "manifest is missing"),
        ({"checksum": "0" * 64, "lineage_checksum": "0" * 64}, "checksum mismatch"),
        ({"lineage_checksum": "1" * 64}, "lineage manifest checksum"),
        ({"write_output": False}, "output file is missing"),
    ],
)
def test_publish_qdown_copyback_forcing_integrity_failures_do_not_publish_display(
    tmp_path: Any,
    forcing_options: dict[str, Any],
    expected_error: str,
) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")
    _seed_run_products(publisher, "run-a")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session, **forcing_options)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code in {"OBJECT_STORE_COPYBACK_FAILED", "OBJECT_STORE_COPYBACK_SOURCE_MISSING"}
    assert error.value.details["run_id"] == "run-a"
    assert error.value.details["forcing_version_id"] == "forcing-1"
    assert error.value.details["object_key"] == FORCING_KEY
    assert expected_error in error.value.details["error"]
    assert not publisher.object_store.exists(f"tiles/hydro/{CYCLE_ID}/q-down/manifest.json")


def test_publish_qdown_copyback_validates_manifest_output_file_checksum_when_present(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")
    _seed_run_products(publisher, "run-a")
    manifest_payload = {
        "forcing_version_id": "forcing-1",
        "files": [{"role": "tsd_forc", "uri": f"{FORCING_KEY}/forcing.tsd.forc", "checksum": "0" * 64}],
    }

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session, manifest_payload=manifest_payload)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["object_key"] == FORCING_KEY
    assert "output file checksum mismatch" in error.value.details["error"]
    _assert_no_qdown_display_advance(publisher)


@pytest.mark.parametrize(
    ("package_uri", "expected_error"),
    [
        ("runs/run-a/", "must use forcing/<source>/<cycle>/<basin>/<model>"),
        ("forcing/gfs/2026061400/basin-1/model-1/extra", "must use forcing/<source>/<cycle>/<basin>/<model>"),
        ("", "Missing forcing metadata field: forcing_package_uri"),
        ("forcing/gfs//basin-1/model-1", "must not contain empty segments"),
        ("forcing/gfs/../basin-1/model-1", "must not contain '..'"),
        ("/forcing/gfs/2026061400/basin-1/model-1", "must not be absolute"),
    ],
)
def test_publish_qdown_copyback_rejects_unsafe_forcing_keys(
    tmp_path: Any,
    package_uri: str,
    expected_error: str,
) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")
    _seed_run_products(publisher, "run-a")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(publisher, session, package_uri=package_uri)

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["run_id"] == "run-a"
    assert error.value.details["forcing_version_id"] == "forcing-1"
    assert expected_error in error.value.details["error"]
    _assert_no_qdown_display_advance(publisher)
    assert not (tmp_path / "shared-object-store/forcing").exists()


def test_publish_qdown_copyback_rejects_forcing_source_symlink(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")
    _seed_run_products(publisher, "run-a")
    object_store_root = Path(publisher.object_store.root)
    outside_forcing = tmp_path / "outside-forcing"
    (outside_forcing / "gfs/2026061400/basin-1/model-1").mkdir(parents=True)
    (object_store_root / "forcing").symlink_to(outside_forcing, target_is_directory=True)

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(
            publisher,
            session,
            write_manifest=False,
            write_output=False,
        )

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["object_key"] == FORCING_KEY
    assert "symlink" in error.value.details["error"]
    _assert_no_qdown_display_advance(publisher)
    assert not (tmp_path / "shared-object-store/forcing").exists()


def test_publish_qdown_copyback_rejects_forcing_source_regular_file(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "shared-object-store")
    _seed_run_products(publisher, "run-a")
    source_file = Path(publisher.object_store.root) / FORCING_KEY
    source_file.parent.mkdir(parents=True)
    source_file.write_text("not a directory", encoding="utf-8")

    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", segments=3)
        _seed_forcing_package(
            publisher,
            session,
            write_manifest=False,
            write_output=False,
        )

        with pytest.raises(PublishError) as error:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert error.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    assert error.value.details["object_key"] == FORCING_KEY
    assert "not a directory" in error.value.details["error"]
    _assert_no_qdown_display_advance(publisher)
    assert not (tmp_path / "shared-object-store/forcing").exists()


def test_publish_qdown_identity_carries_all_nine_fields(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store() as session:
        _insert_run(session, run_id="run-a", segments=3)

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

    identity = result.layers[0]["identity"]
    expected_keys = {
        "run_id",
        "source",
        "cycle_time",
        "model_id",
        "basin_version_id",
        "river_network_version_id",
        "forcing_version_id",
        "station_count",
        "station_count_source",
        "segment_count",
    }
    assert expected_keys.issubset(identity.keys())
    assert identity["run_id"] == "run-a"
    assert identity["source"] == SOURCE_ID
    assert identity["model_id"] == "model-1"
    assert identity["basin_version_id"] == "basin-1"
    assert identity["river_network_version_id"] == "rivnet-1"
    assert identity["forcing_version_id"] == "forcing-1"
    assert identity["segment_count"] == 3
    assert identity["station_count"] == 3
    assert identity["station_count_source"] == "river_segment_proxy"


# --------------------------------------------------------------------------- #
# Scenario 2: private workspace URI rejection
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "output_uri",
    [
        "/scratch/run/out",
        ".nhms-runs/run-a/output",
        "file:///tmp/run-a/output",
        "/var/lib/run-a/output",
    ],
)
def test_publish_qdown_rejects_private_workspace_uri(tmp_path: Any, output_uri: str) -> None:
    publisher = _publisher(tmp_path / output_uri.replace("/", "_"))
    with _store() as session:
        _insert_run(session, run_id="run-a", segments=2, output_uri=output_uri)

        with pytest.raises(PublishError) as excinfo:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert excinfo.value.error_code == "DISPLAY_BOUNDARY_VIOLATION"


def test_publish_qdown_rejects_private_run_manifest_uri(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store() as session:
        _insert_run(
            session,
            run_id="run-a",
            segments=2,
            output_uri="published://tiles/hydro",
            run_manifest_uri="/scratch/run-a/manifest.json",
        )

        with pytest.raises(PublishError) as excinfo:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert excinfo.value.error_code == "DISPLAY_BOUNDARY_VIOLATION"


# --------------------------------------------------------------------------- #
# Scenario 5: strict product identity
# --------------------------------------------------------------------------- #
def test_publish_qdown_missing_lineage_raises_identity_incomplete(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store() as session:
        # Sole run is identity-incomplete -> the whole cycle has nothing
        # publishable, so the cycle-level PUBLISH_IDENTITY_INCOMPLETE is raised.
        _insert_run(session, run_id="run-a", segments=2, forcing_version_id=None)

        with pytest.raises(PublishError) as excinfo:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    error = excinfo.value
    assert error.error_code == "PUBLISH_IDENTITY_INCOMPLETE"
    # Cycle-level shape (F5): blockers, not raw missing_fields, carry the failure.
    assert error.details["quality_state"] == "unavailable"
    blocker_codes = {blocker["code"] for blocker in error.details["residual_blockers"]}
    assert "PUBLISH_IDENTITY_INCOMPLETE" in blocker_codes


def test_publish_qdown_missing_model_id_raises_identity_incomplete(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store() as session:
        _insert_run(session, run_id="run-a", segments=2, model_id=None)

        with pytest.raises(PublishError) as excinfo:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    error = excinfo.value
    assert error.error_code == "PUBLISH_IDENTITY_INCOMPLETE"
    blockers = error.details["residual_blockers"]
    assert any(
        blocker["code"] == "PUBLISH_IDENTITY_INCOMPLETE" and blocker.get("run_id") == "run-a"
        for blocker in blockers
    )


# --------------------------------------------------------------------------- #
# Scenario 6: error branches
# --------------------------------------------------------------------------- #
def test_publish_qdown_cycle_without_database_url_raises(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path, database_url=None)

    with pytest.raises(PublishError) as excinfo:
        publisher.publish_qdown_cycle(CYCLE_ID)

    assert excinfo.value.error_code == "DATABASE_URL_MISSING"


def test_publish_qdown_non_canonical_cycle_id_raises(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store() as session:
        _insert_run(session, run_id="run-a", segments=2)

        with pytest.raises(PublishError) as excinfo:
            publisher._publish_qdown_from_database(session, "not-a-canonical-cycle")

    assert excinfo.value.error_code == "NON_CANONICAL_CYCLE_ID"


def test_publish_qdown_no_publishable_runs_raises(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store() as session:
        # A run that does not qualify (wrong status) -> nothing publishable.
        _insert_run(session, run_id="run-a", segments=2, status="running")

        with pytest.raises(PublishError) as excinfo:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert excinfo.value.error_code == "NO_PUBLISHABLE_QDOWN_PRODUCTS"


def test_publish_qdown_missing_hydro_run_table_raises_schema_missing(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store(create_hydro=False) as session:
        with pytest.raises(PublishError) as excinfo:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    assert excinfo.value.error_code == "DELIVERY_SCHEMA_MISSING"


@pytest.mark.parametrize("legacy_present", [False, True])
def test_publish_qdown_river_catalog_window(tmp_path: Any, legacy_present: bool) -> None:
    publisher = _publisher(tmp_path)
    with _store() as session:
        session.execute(text("DROP TABLE hydro.river_timeseries"))
        if not legacy_present:
            session.execute(text("DROP TABLE hydro.river_timeseries_legacy"))
        with pytest.raises(PublishError) as excinfo:
            publisher._publish_qdown_from_database(session, CYCLE_ID)
        assert excinfo.value.error_code == "DELIVERY_SCHEMA_MISSING"


# --------------------------------------------------------------------------- #
# Scenario 7: duplicate / reparse idempotency
# --------------------------------------------------------------------------- #
def test_publish_qdown_twice_is_idempotent(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store() as session:
        _insert_run(session, run_id="run-a", segments=3)
        _insert_run(session, run_id="run-b", segments=2)

        first = publisher._publish_qdown_from_database(session, CYCLE_ID)
        second = publisher._publish_qdown_from_database(session, CYCLE_ID)

    # Re-publishing the same cycle overwrites artifacts; layer count never doubles.
    assert len(first.layers) == len(second.layers) == 2
    first_ids = sorted(layer["layer_id"] for layer in first.layers)
    second_ids = sorted(layer["layer_id"] for layer in second.layers)
    assert first_ids == second_ids == [_layer_id("run-a"), _layer_id("run-b")]

    # Object store holds a single canonical manifest (overwritten, not duplicated).
    manifest_key = f"tiles/hydro/{CYCLE_ID}/q-down/manifest.json"
    manifest = json.loads(publisher.object_store.read_bytes(manifest_key))
    assert manifest["published_basins"] == 2


# --------------------------------------------------------------------------- #
# F1: map.tile_layer DB registration (and never-break missing-table tolerance)
# --------------------------------------------------------------------------- #
def test_publish_qdown_registers_layer_in_tile_layer_table(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store(create_tile_layer=True) as session:
        _insert_run(session, run_id="run-a", segments=3)

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

        # F1: a tile_layer row was upserted + committed for the published layer.
        row = session.execute(
            text(
                """
                SELECT layer_id, layer_type, source_run_id, variable,
                       tile_format, tile_uri_template, published_flag
                FROM map.tile_layer
                WHERE layer_id = :layer_id
                """
            ),
            {"layer_id": _layer_id("run-a")},
        ).mappings().first()

    assert result.lineage["db_registered"] is True
    assert row is not None
    assert row["layer_type"] == "q_down_timeseries"
    assert row["source_run_id"] == "run-a"
    assert row["variable"] == "q_down"
    assert row["tile_format"] == "geojson_timeseries"
    assert bool(row["published_flag"]) is True

    # tile_uri_template points at the written per-run manifest URI.
    manifest_uri = publisher.object_store.uri_for_key(
        f"tiles/hydro/{CYCLE_ID}/q-down/run-a/rivnet-1/manifest.json"
    )
    assert row["tile_uri_template"] == manifest_uri


def test_publish_qdown_tolerates_missing_tile_layer_table(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    # never-break: no map.tile_layer table at all.
    with _store(create_tile_layer=False) as session:
        _insert_run(session, run_id="run-a", segments=2)

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

    # Still published to the object store, but no DB registration happened.
    assert result.status == "published"
    assert len(result.layers) == 1
    assert result.lineage["db_registered"] is False
    assert publisher.object_store.exists(
        f"tiles/hydro/{CYCLE_ID}/q-down/run-a/rivnet-1/manifest.json"
    )


# --------------------------------------------------------------------------- #
# F2: one run spanning two river networks -> two distinct, non-colliding layers
# --------------------------------------------------------------------------- #
def test_publish_qdown_run_across_two_networks_yields_two_layers(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store(create_tile_layer=True) as session:
        # Single run_id, q_down rows split over two river_network_version_ids.
        _insert_run(session, run_id="run-a", river_network_version_id="rivnet-1", segments=3)
        _insert_run(
            session,
            run_id="run-a",
            river_network_version_id="rivnet-2",
            segments=2,
            insert_run_row=False,
        )

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

        layer_rows = session.execute(
            text("SELECT layer_id FROM map.tile_layer ORDER BY layer_id")
        ).scalars().all()

    # Two distinct layers, one per network segment, no collision/overwrite.
    layer_ids = {layer["layer_id"] for layer in result.layers}
    assert layer_ids == {_layer_id("run-a", "rivnet-1"), _layer_id("run-a", "rivnet-2")}
    assert len(result.layers) == 2
    assert set(layer_rows) == layer_ids

    # Two separate per-network manifests written to distinct keys.
    assert publisher.object_store.exists(
        f"tiles/hydro/{CYCLE_ID}/q-down/run-a/rivnet-1/manifest.json"
    )
    assert publisher.object_store.exists(
        f"tiles/hydro/{CYCLE_ID}/q-down/run-a/rivnet-2/manifest.json"
    )

    # cycle manifest: distinct run -> published_basins=1; run x network -> products=2.
    cycle_manifest = json.loads(
        publisher.object_store.read_bytes(f"tiles/hydro/{CYCLE_ID}/q-down/manifest.json")
    )
    assert cycle_manifest["published_basins"] == 1
    assert cycle_manifest["published_products"] == 2
    assert cycle_manifest["source_run_ids"] == ["run-a"]


# --------------------------------------------------------------------------- #
# F5: per-run identity skip (one incomplete run must not sink its peers)
# --------------------------------------------------------------------------- #
def test_publish_qdown_skips_only_identity_incomplete_run(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store(create_tile_layer=True) as session:
        _insert_run(session, run_id="run-a", segments=3)  # complete
        _insert_run(session, run_id="run-b", segments=2, forcing_version_id=None)  # incomplete

        result = publisher._publish_qdown_from_database(session, CYCLE_ID)

        layer_rows = session.execute(
            text("SELECT layer_id FROM map.tile_layer ORDER BY layer_id")
        ).scalars().all()

    # Only the complete run publishes; the incomplete one is skipped, not fatal.
    assert result.status == "published"
    layer_ids = {layer["layer_id"] for layer in result.layers}
    assert layer_ids == {_layer_id("run-a")}
    assert set(layer_rows) == {_layer_id("run-a")}

    # Degraded cycle with the skipped run recorded as a residual blocker.
    assert result.lineage["quality_state"] == "degraded"
    incomplete = [
        blocker
        for blocker in result.lineage["residual_blockers"]
        if blocker["code"] == "PUBLISH_IDENTITY_INCOMPLETE"
    ]
    assert incomplete, "skipped run must surface a PUBLISH_IDENTITY_INCOMPLETE blocker"
    assert any(blocker.get("run_id") == "run-b" for blocker in incomplete)


def test_publish_qdown_all_runs_incomplete_raises(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    with _store(create_tile_layer=True) as session:
        _insert_run(session, run_id="run-a", segments=2, forcing_version_id=None)
        _insert_run(session, run_id="run-b", segments=2, model_id=None)

        with pytest.raises(PublishError) as excinfo:
            publisher._publish_qdown_from_database(session, CYCLE_ID)

    # Only when *every* candidate run is incomplete does the cycle fail.
    assert excinfo.value.error_code == "PUBLISH_IDENTITY_INCOMPLETE"


# --------------------------------------------------------------------------- #
# F6: public entry (publish_qdown_cycle) happy path through a real engine.
#
# publish_qdown_cycle builds its own engine via create_engine(self.database_url),
# so to make schema.table resolve there we register a class-level "connect"
# listener that ATTACHes each schema as a *file* database (in-memory ATTACH is
# per-connection and would hide the seeded data from the publisher's connection).
# Class-level listeners fire for every Engine, so we always remove ours in a
# finally block to avoid polluting other fixtures/tests.
# --------------------------------------------------------------------------- #
def test_publish_qdown_cycle_public_entry_happy_path(tmp_path: Any) -> None:
    # `core` joined the list with #1442: the discovery aggregate restores the
    # network text from core.river_network_version.
    schemas = ("hydro", "ops", "map", "core")
    schema_files = {name: tmp_path / f"{name}.db" for name in schemas}
    db_url = f"sqlite:///{tmp_path / 'main.db'}"

    def _attach_all(dbapi_conn: Any, _rec: Any) -> None:  # pragma: no cover - sqlite hook
        for name in schemas:
            dbapi_conn.execute(f"ATTACH DATABASE '{schema_files[name]}' AS {name}")

    event.listen(Engine, "connect", _attach_all)
    try:
        # Seed through a dedicated engine that shares the same ATTACHed files.
        seed_engine = create_engine(db_url, future=True)
        with Session(seed_engine) as session:
            _create_hydro_tables(session)
            _create_tile_layer_table(session)
            _insert_run(session, run_id="run-a", segments=3)
            session.commit()
        seed_engine.dispose()

        publisher = _publisher(tmp_path, database_url=db_url)
        result = publisher.publish_qdown_cycle(CYCLE_ID)
    finally:
        event.remove(Engine, "connect", _attach_all)

    # The public entry constructs the engine, translates errors, manages the
    # session lifecycle, and runs the real publish path end to end.
    assert result.status == "published"
    assert len(result.layers) == 1
    assert {layer["layer_id"] for layer in result.layers} == {_layer_id("run-a")}
    assert result.lineage["db_registered"] is True
    assert publisher.object_store.exists(
        f"tiles/hydro/{CYCLE_ID}/q-down/run-a/rivnet-1/manifest.json"
    )


def test_publish_qdown_cycle_public_entry_translates_engine_failure(tmp_path: Any) -> None:
    # A malformed/unopenable database_url must be translated into QDOWN_PUBLISH_FAILED
    # by the public entry's exception boundary (real postgres happy paths were
    # additionally covered on the retired node-22 host).
    bad_dir = tmp_path / "missing-dir"
    publisher = _publisher(tmp_path, database_url=f"sqlite:///{bad_dir / 'no.db'}")

    with pytest.raises(PublishError) as excinfo:
        publisher.publish_qdown_cycle(CYCLE_ID)

    assert excinfo.value.error_code == "QDOWN_PUBLISH_FAILED"


# --------------------------------------------------------------------------- #
# F7/G: private-display-path unit assertions (positive + boundary cases)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "private_path",
    [
        "/home/frd_muziyao/run-a/output",
        "/root/run-a/output",
        "file:///home/user/output",
        "file:///root/secret",
        "/scratch/run/out",
        "/tmp/run-a",
        ".nhms-runs/run-a/output",
        # percent-encoded escapes are decoded before the absolute-path check.
        "file:///home/%2e%2e/run-a",
        "file:///%2froot/run-a",
    ],
)
def test_is_private_display_path_rejects_private(private_path: str) -> None:
    assert _is_private_display_path(private_path) is True


@pytest.mark.parametrize(
    "public_path",
    [
        "published://tiles/hydro/run-a/manifest.json",
        "tiles/hydro/run-a/manifest.json",  # relative object-store key
        "s3://bucket/tiles/hydro/manifest.json",
        "",
    ],
)
def test_is_private_display_path_allows_public(public_path: str) -> None:
    assert _is_private_display_path(public_path) is False


# --------------------------------------------------------------------------- #
# canonical precipitation mirror (#2008, canonical-precip-copyback)
#
# The mirror's only caller is the public entry point
# TilePublisher.copyback_canonical_precip (#2068): every failure is swallowed
# into the summary it returns, which that caller records at its own receipt
# outlet -- never a q_down publish, which no longer mirrors anything.
# Every case here calls the entry point unguarded, so "does not raise" needs no
# assertion of its own: an escaping exception errors the test.
# Keyspace (design.md D3): canonical/<storage_source>/<cycle_token>/
# prcp_rate_or_amount/ plus every canonical/<storage_source>/grid/<grid_id>/.
# --------------------------------------------------------------------------- #
GFS_LEAD_HOURS = tuple(range(3, 169, 3))  # f003..f168 -- the 56 real GFS files


def _prcp_tree_key(storage_source: str, cycle: str) -> str:
    return f"canonical/{storage_source}/{cycle}/prcp_rate_or_amount"


def _grid_tree_key(storage_source: str, grid_id: str) -> str:
    return f"canonical/{storage_source}/grid/{grid_id}"


def _seed_canonical_precip(
    publisher: TilePublisher,
    *,
    storage_source: str = "gfs",
    cycle: str = COMPACT_TIME,
    grid_id: str = "gfs_0p25",
    leads: tuple[int, ...] = GFS_LEAD_HOURS,
    write_grid_json: bool = True,
) -> dict[str, bytes]:
    """Seed one canonical cycle on the production root; returns key -> bytes."""

    payloads: dict[str, bytes] = {}
    prcp_key = _prcp_tree_key(storage_source, cycle)
    for lead in leads:
        key = f"{prcp_key}/{storage_source}_{cycle}_prcp_rate_or_amount_f{lead:03d}.nc"
        payload = f"prcp:{storage_source}:{cycle}:{lead:03d}".encode("utf-8")
        publisher.object_store.write_bytes_atomic(key, payload)
        payloads[key] = payload
    grid_key = _grid_tree_key(storage_source, grid_id)
    if write_grid_json:
        grid_payload = json.dumps({"grid_id": grid_id, "nx": 4, "ny": 3}).encode("utf-8")
        publisher.object_store.write_bytes_atomic(f"{grid_key}/grid.json", grid_payload)
        payloads[f"{grid_key}/grid.json"] = grid_payload
    else:
        (Path(publisher.object_store.root) / grid_key).mkdir(parents=True, exist_ok=True)
    return payloads


def _assert_no_copyback_residue(root: Path) -> None:
    residue = sorted(str(path) for path in Path(root).rglob("*") if ".copyback" in path.name)
    assert residue == []


def _assert_qdown_copyback_intact(
    copyback_root: Path,
    run_id: str = "run-a",
    forcing_key: str = FORCING_KEY,
) -> None:
    """A q_down publish's own copyback products landed and are intact."""

    assert (copyback_root / f"runs/{run_id}/input/manifest.json").exists()
    assert (copyback_root / f"runs/{run_id}/output/q.rivqdown.csv").read_bytes() == b"seg,q\n1,2\n"
    assert (copyback_root / f"{forcing_key}/forcing_package.json").exists()


def _publish_with_canonical_precip(
    publisher: TilePublisher,
    *,
    cycle_id: str = CYCLE_ID,
    source_id: str = SOURCE_ID,
    forcing_key: str = FORCING_KEY,
) -> PublishResult:
    with _store(create_met=True) as session:
        _insert_run(session, run_id="run-a", source_id=source_id, segments=3)
        _seed_forcing_package(publisher, session, package_key=forcing_key)
        return publisher._publish_qdown_from_database(session, cycle_id)


def _file_mtimes(root: Path) -> dict[str, int]:
    return {
        path.relative_to(root).as_posix(): path.stat().st_mtime_ns
        for path in root.rglob("*")
        if path.is_file()
    }


def test_copyback_canonical_precip_mirrors_products(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    payloads = _seed_canonical_precip(publisher)
    assert len(payloads) == 57

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload
    assert mirror["status"] == "ok"
    assert mirror["file_count"] == 57
    assert mirror["storage_source"] == "gfs"
    assert mirror["cycle"] == COMPACT_TIME
    assert mirror["trees"] == [
        {
            "object_key": _prcp_tree_key("gfs", COMPACT_TIME),
            "action": "copy",
            "status": "copied",
            "file_count": 56,
            "byte_count": sum(
                len(payload) for key, payload in payloads.items() if key.endswith(".nc")
            ),
        },
        {
            "object_key": _grid_tree_key("gfs", "gfs_0p25"),
            "action": "copy",
            "status": "copied",
            "file_count": 1,
            "byte_count": len(payloads[f"{_grid_tree_key('gfs', 'gfs_0p25')}/grid.json"]),
        },
    ]
    # The caller pushes this summary through redact_payload() on its way to its
    # own receipt outlet; nothing in an `ok` payload may be blanked.
    assert "[redacted]" not in json.dumps(redact_payload(mirror))
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_mirror_is_idempotent(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher)

    first = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)
    assert first is not None
    assert first["status"] == "ok"
    mtimes_before = _file_mtimes(copyback_root / "canonical")

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "skipped"
    assert mirror["reason"] == "trees_already_mirrored"
    assert mirror["file_count"] == 57
    assert [(tree["action"], tree["status"]) for tree in mirror["trees"]] == [
        ("skip", "skipped"),
        ("skip", "skipped"),
    ]
    assert _file_mtimes(copyback_root / "canonical") == mtimes_before
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_mirror_replaces_partial_tree(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    payloads = _seed_canonical_precip(publisher)
    assert publisher.copyback_canonical_precip("gfs", COMPACT_TIME) is not None

    prcp_key = _prcp_tree_key("gfs", COMPACT_TIME)
    dropped = f"{prcp_key}/gfs_{COMPACT_TIME}_prcp_rate_or_amount_f003.nc"
    resized = f"{prcp_key}/gfs_{COMPACT_TIME}_prcp_rate_or_amount_f006.nc"
    (copyback_root / dropped).unlink()
    (copyback_root / resized).write_bytes(b"short")
    grid_mtimes_before = _file_mtimes(copyback_root / _grid_tree_key("gfs", "gfs_0p25"))

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "ok"
    assert mirror["file_count"] == 57
    assert [(tree["object_key"], tree["action"], tree["status"]) for tree in mirror["trees"]] == [
        (prcp_key, "copy", "copied"),
        (_grid_tree_key("gfs", "gfs_0p25"), "skip", "skipped"),
    ]
    assert (copyback_root / dropped).read_bytes() == payloads[dropped]
    assert (copyback_root / resized).read_bytes() == payloads[resized]
    assert _file_mtimes(copyback_root / _grid_tree_key("gfs", "gfs_0p25")) == grid_mtimes_before
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_missing_source_does_not_raise(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert mirror["missing_path"] == str(
        Path(publisher.object_store.root) / _prcp_tree_key("gfs", COMPACT_TIME)
    )
    assert "error" not in mirror
    # A failed record never claims a file count, and the failure landed in the
    # read-only plan phase, so there is no tree list to report either.
    assert "file_count" not in mirror
    assert "trees" not in mirror
    assert not (copyback_root / "canonical").exists()
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_missing_grid_json_does_not_raise(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6), write_grid_json=False)

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert mirror["missing_path"] == str(
        Path(publisher.object_store.root) / _grid_tree_key("gfs", "gfs_0p25") / "grid.json"
    )
    # The plan phase runs before any write, so the destination stays untouched.
    assert "file_count" not in mirror
    assert "trees" not in mirror
    assert not (copyback_root / "canonical").exists()
    _assert_no_copyback_residue(copyback_root)


# --------------------------------------------------------------------------- #
# `canonical/<S>/grid/` discovery. Both producers list
# `canonical/<storage_source>/grid/*/` and mirror only the directories; the name
# check applies to those.
# --------------------------------------------------------------------------- #
def test_copyback_canonical_precip_non_directory_beside_grid_dirs_is_ignored(tmp_path: Any) -> None:
    """A non-directory in `grid/` is not a tree to mirror -- safe-named or not.

    The mirror still reports `ok` and still carries the `prcp_rate_or_amount`
    tree.
    """

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    payloads = _seed_canonical_precip(publisher, leads=(3, 6))
    grid_dir = (Path(publisher.object_store.root) / _grid_tree_key("gfs", "gfs_0p25")).parent
    (grid_dir / "README").write_bytes(b"an operator note, a _SAFE_ID_RE-conforming name")
    (grid_dir / ".stray").write_bytes(b"a leftover, a name _SAFE_ID_RE rejects")

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "ok", mirror
    assert [tree["object_key"] for tree in mirror["trees"]] == [
        _prcp_tree_key("gfs", COMPACT_TIME),
        _grid_tree_key("gfs", "gfs_0p25"),
    ]
    assert mirror["file_count"] == 3
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload
    # Neither entry is part of the discovery set, so neither is mirrored.
    assert sorted(path.name for path in (copyback_root / "canonical/gfs/grid").iterdir()) == ["gfs_0p25"]
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_unsafe_named_grid_directory_fails_the_mirror(tmp_path: Any) -> None:
    """A *directory* whose name fails `_SAFE_ID_RE` is refused by name.

    The mirror fails with a `SafeFilesystemError` naming the entry, and nothing
    is mirrored.
    """

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    (Path(publisher.object_store.root) / "canonical/gfs/grid/.hidden_grid").mkdir()

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert mirror["error_type"] == "SafeFilesystemError"
    assert mirror["error"] == "Unsafe canonical grid entry name: canonical/gfs/grid/.hidden_grid"
    assert "missing_path" not in mirror
    assert "file_count" not in mirror
    assert not (copyback_root / "canonical").exists()
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_symlinked_grid_entry_is_refused(tmp_path: Any) -> None:
    """A symlinked entry under `canonical/<S>/grid/` mirrors no tree and is
    reported as a `SafeFilesystemError` containing "must not be a symlink".
    """

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    outside = tmp_path / "outside" / "evil_grid"
    outside.mkdir(parents=True)
    (outside / "grid.json").write_bytes(b'{"grid_id": "outside-the-source-root"}')
    (Path(publisher.object_store.root) / "canonical/gfs/grid/evil_grid").symlink_to(outside)

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert mirror["error_type"] == "SafeFilesystemError"
    assert "must not be a symlink" in mirror["error"]
    assert "missing_path" not in mirror
    assert not (copyback_root / "canonical").exists()
    _assert_no_copyback_residue(copyback_root)

def test_copyback_canonical_precip_absent_grid_dir_reports_the_missing_path(tmp_path: Any) -> None:
    """No `canonical/<S>/grid/` at all: the path really is missing."""

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6), write_grid_json=False)
    grid_dir = Path(publisher.object_store.root) / "canonical/gfs/grid"
    shutil.rmtree(grid_dir)
    assert not grid_dir.exists()

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert mirror["missing_path"] == str(grid_dir)
    assert "error" not in mirror
    assert "file_count" not in mirror
    assert "trees" not in mirror
    # The plan phase failed before phase 2, so nothing was mirrored at all.
    assert not (copyback_root / "canonical").exists()
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_childless_grid_dir_reports_an_error_not_a_missing_path(
    tmp_path: Any,
) -> None:
    """A `grid/` that exists and lists but holds no `<grid_id>` is an error.

    `missing_path` names a path that is missing, and the same value is emitted
    for a genuinely absent `grid/`; reporting it here would make the two states
    indistinguishable in lineage while dropping the cause entirely, because
    `missing_path` and `error`/`error_type` are mutually exclusive.
    """

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6), write_grid_json=False)
    grid_dir = Path(publisher.object_store.root) / "canonical/gfs/grid"
    shutil.rmtree(grid_dir / "gfs_0p25")
    assert grid_dir.is_dir() and list(grid_dir.iterdir()) == []

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert "missing_path" not in mirror
    assert mirror["error_type"] == "SafeFilesystemError"
    assert mirror["error"] == "No canonical grid directory under canonical/gfs/grid"
    assert "file_count" not in mirror
    assert "trees" not in mirror
    assert not (copyback_root / "canonical").exists()
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_counts_describe_what_the_copy_phase_wrote(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Plan-phase counts must never reach a `copied` record: the source moves.

    The converter finishes another lead between the read-only plan stat and the
    copy, so the plan measured 2 files while the copy helper mirrored 3. Every
    number on a `copied` tree -- `file_count`, `byte_count` -- and the top-level
    sum must therefore describe the tree the helper actually wrote, which is
    what the copyback root holds. A static fixture cannot see this: with a source
    that never changes, the plan-phase and helper counts are identical.
    """

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    prcp_key = _prcp_tree_key("gfs", COMPACT_TIME)
    late_lead_key = f"{prcp_key}/gfs_{COMPACT_TIME}_prcp_rate_or_amount_f009.nc"
    # Deliberately a different length from the seeded payloads, so a byte_count
    # taken from the plan phase cannot coincide with the one on disk.
    late_lead_payload = b"prcp:gfs:the-lead-that-landed-after-the-plan-stat"
    original_plan = TilePublisher._plan_canonical_precip_tree
    already_planned: list[str] = []

    def plan_then_let_the_converter_finish_another_lead(
        self: Any,
        key: str,
        copyback_store: Any,
        **kwargs: Any,
    ) -> Any:
        plan = original_plan(self, key, copyback_store, **kwargs)
        if key == prcp_key and not already_planned:
            already_planned.append(key)
            self.object_store.write_bytes_atomic(late_lead_key, late_lead_payload)
        return plan

    monkeypatch.setattr(
        TilePublisher,
        "_plan_canonical_precip_tree",
        plan_then_let_the_converter_finish_another_lead,
    )

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert already_planned == [prcp_key]
    assert mirror is not None
    assert mirror["status"] == "ok", mirror
    mirrored_prcp = sorted((copyback_root / prcp_key).iterdir())
    assert [path.name for path in mirrored_prcp] == [
        f"gfs_{COMPACT_TIME}_prcp_rate_or_amount_f003.nc",
        f"gfs_{COMPACT_TIME}_prcp_rate_or_amount_f006.nc",
        f"gfs_{COMPACT_TIME}_prcp_rate_or_amount_f009.nc",
    ]
    prcp_tree = next(tree for tree in mirror["trees"] if tree["object_key"] == prcp_key)
    assert prcp_tree["status"] == "copied"
    # Both numbers describe the file set the helper wrote, so they cannot
    # describe different file sets from each other or from the destination.
    assert prcp_tree["file_count"] == len(mirrored_prcp) == 3
    assert prcp_tree["byte_count"] == sum(path.stat().st_size for path in mirrored_prcp)
    # The top-level count is summed after the copy phase, so it counts the late
    # lead too: 3 `.nc` plus `grid.json`.
    mirrored_files = [path for path in (copyback_root / "canonical").rglob("*") if path.is_file()]
    assert mirror["file_count"] == len(mirrored_files) == 4
    _assert_no_copyback_residue(copyback_root)

def test_copyback_canonical_precip_symlinked_entry_does_not_raise(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    prcp_dir = Path(publisher.object_store.root) / _prcp_tree_key("gfs", COMPACT_TIME)
    (prcp_dir / "linked.nc").symlink_to(prcp_dir / f"gfs_{COMPACT_TIME}_prcp_rate_or_amount_f003.nc")

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert mirror["error_type"] == "SafeFilesystemError"
    assert "must not be a symlink" in mirror["error"]
    assert "missing_path" not in mirror
    assert "file_count" not in mirror
    assert "trees" not in mirror
    # The caller redacts before it writes its receipt; a `failed` payload must
    # stay legible too (no key here matches SENSITIVE_KEY_RE).
    assert "[redacted]" not in json.dumps(redact_payload(mirror))
    assert not (copyback_root / "canonical").exists()
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_write_error_does_not_raise(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    original_write = type(publisher.object_store).write_bytes_atomic

    def fail_canonical_write(self: Any, key_or_uri: str, content: bytes) -> str:
        # The seeding above ran before this patch and the mirror's only
        # `write_bytes_atomic` calls are its own `canonical/` temp-tree writes on
        # the copyback root, so both clauses exclude nothing as this test stands.
        # They are kept to match the sibling injection helpers and to stay honest
        # if a second root or a non-`canonical/` write ever appears here.
        if self.root == copyback_root.resolve() and "canonical/" in key_or_uri:
            raise OSError("disk gone")
        return original_write(self, key_or_uri, content)

    monkeypatch.setattr("packages.common.object_store.LocalObjectStore.write_bytes_atomic", fail_canonical_write)

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert mirror["error_type"] == "OSError"
    assert "disk gone" in mirror["error"]
    # The injection fires on the very first file of the first tree, so nothing
    # was ever promoted: no tree may claim "copied", and the record carries no
    # file_count because the mirror holds nothing for this cycle.
    assert [(tree["action"], tree["status"]) for tree in mirror["trees"]] == [
        ("copy", "pending"),
        ("copy", "pending"),
    ]
    assert "file_count" not in mirror
    assert not (copyback_root / _prcp_tree_key("gfs", COMPACT_TIME)).exists()
    _assert_no_copyback_residue(copyback_root)


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root bypasses the mode bits this test relies on to deny the read",
)
def test_copyback_canonical_precip_object_store_error_does_not_raise(tmp_path: Any) -> None:
    """An unreadable source file fails the mirror as `ObjectStoreError`, not `OSError`.

    `LocalObjectStore.read_bytes_limited` wraps `OSError` into `ObjectStoreError`,
    a `RuntimeError` subclass, so this is the class the copy path raises when no
    test double is in play.
    """

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    payloads = _seed_canonical_precip(publisher, leads=(3, 6))
    unreadable = Path(publisher.object_store.root) / next(
        key for key in payloads if key.endswith(".nc")
    )
    unreadable.chmod(0o000)

    try:
        # `finally` only restores the mode bits -- no exception is caught, so a
        # raising mirror still fails this test.
        mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)
    finally:
        unreadable.chmod(0o644)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert mirror["error_type"] == "ObjectStoreError"
    assert "file_count" not in mirror
    assert not (copyback_root / _prcp_tree_key("gfs", COMPACT_TIME)).exists()
    _assert_no_copyback_residue(copyback_root)


# The mirror's *own* rollback branch: the first tree must be promoted before the
# batch fails, otherwise `rollback_log` is empty and the branch never runs. The
# injection is therefore scoped to `/grid/` keys -- `pending` is ordered
# [prcp, grid...], so prcp promotes and grid then blows the batch up.
def _fail_grid_writes(
    monkeypatch: pytest.MonkeyPatch,
    copyback_root: Path,
    *,
    before_raise: Any = None,
    key_marker: str = "/grid/",
) -> None:
    original_write = LocalObjectStore.write_bytes_atomic

    def fail_grid_write(self: Any, key_or_uri: str, content: bytes) -> str:
        # `key_marker` carries no trailing slash for a single grid id, because
        # the write goes to the temp tree `<grid_id>.copyback.<hex>/`.
        if self.root == copyback_root.resolve() and key_marker in key_or_uri:
            if before_raise is not None:
                before_raise()
            raise OSError("disk gone")
        return original_write(self, key_or_uri, content)

    monkeypatch.setattr("packages.common.object_store.LocalObjectStore.write_bytes_atomic", fail_grid_write)


def _tree_bytes(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_copyback_canonical_precip_rollback_removes_a_promoted_tree(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    # A sibling tree the mirror must not touch. Pre-staged rather than produced
    # by a q_down publish: the public entry point writes `canonical/` and
    # nothing else, so `runs/` has to already exist for "left alone" to have an
    # oracle -- an absent tree would make the assertion vacuous.
    sibling_run = copyback_root / "runs" / "run-a" / "output"
    sibling_run.mkdir(parents=True)
    (sibling_run / "q.rivqdown.csv").write_bytes(b"seg,q\n1,2\n")
    sibling_before = _tree_bytes(copyback_root / "runs")
    _fail_grid_writes(monkeypatch, copyback_root)
    prcp_key = _prcp_tree_key("gfs", COMPACT_TIME)

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert mirror["error_type"] == "OSError"
    assert "file_count" not in mirror
    assert [(tree["object_key"], tree["action"], tree["status"]) for tree in mirror["trees"]] == [
        (prcp_key, "copy", "rolled_back"),
        (_grid_tree_key("gfs", "gfs_0p25"), "copy", "pending"),
    ]
    assert "rollback_error" not in mirror
    # Assert the *tree* is gone, not `canonical/`: rollback removes the promoted
    # tree, and the empty parents it was created under legitimately survive.
    assert not (copyback_root / prcp_key).exists()
    # The rollback removed a tree under this root; the sibling tree beside it is
    # byte-for-byte what it was before the mirror ran.
    assert _tree_bytes(copyback_root / "runs") == sibling_before
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_rollback_restores_a_stale_tree(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    primed = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)
    assert primed is not None
    assert primed["status"] == "ok"

    prcp_key = _prcp_tree_key("gfs", COMPACT_TIME)
    grid_key = _grid_tree_key("gfs", "gfs_0p25")
    # Both trees must plan a copy: a skipped grid tree would never reach the
    # injected write and the batch would simply succeed.
    (copyback_root / prcp_key / f"gfs_{COMPACT_TIME}_prcp_rate_or_amount_f003.nc").write_bytes(b"stale")
    (copyback_root / grid_key / "grid.json").write_bytes(b"{}")
    stale_before = _tree_bytes(copyback_root / prcp_key)
    _fail_grid_writes(monkeypatch, copyback_root)

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert [tree["status"] for tree in mirror["trees"]] == ["rolled_back", "pending"]
    assert "file_count" not in mirror
    # The backup_dir restore branch ran: the destination is byte-for-byte the
    # stale tree it held before the run, not a half-replaced mixture.
    assert _tree_bytes(copyback_root / prcp_key) == stale_before
    assert (copyback_root / grid_key / "grid.json").read_bytes() == b"{}"
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_rollback_restores_the_commit_clone_at_the_lane_mode(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """#2100 D3: the tree a rollback puts back is `0o2775`, not `0o755`.

    Two branches restore a canonical tree and only this one can discriminate the
    `directory_mode` threaded into `_commit_qdown_copyback_batch`. The sibling
    `…_restores_a_stale_tree` exercises the rename-back of the backup, whose
    mode is whatever the lane already gave it, so it stays green either way.
    Here the commit is driven past its clone -- the `rmtree_no_follow` of the
    original `.copyback-backup.<uuid>` is made to raise -- which puts the
    `.copyback-rollback.<uuid>` clone into `remaining_for_rollback`; that clone
    is a *fresh* tree, chmod'ed by `_clone_copyback_backup_tree_no_follow`, and
    it is what `_rollback_qdown_copyback_batch` renames into place.
    """

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    primed = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)
    assert primed is not None and primed["status"] == "ok"
    prcp_key = _prcp_tree_key("gfs", COMPACT_TIME)
    cycle_dir = (copyback_root / prcp_key).parent
    primed_bytes = _tree_bytes(copyback_root / prcp_key)
    # Only the precipitation tree plans a copy; the grid tree stays identical,
    # so the batch holds exactly the one entry whose backup is cloned.
    publisher.object_store.write_bytes_atomic(
        f"{prcp_key}/gfs_{COMPACT_TIME}_prcp_rate_or_amount_f003.nc", b"fresh"
    )
    original_rmtree = publisher_module.rmtree_no_follow

    def fail_backup_cleanup_after_the_clone(
        path: Path,
        *,
        containment_root: Path | None = None,
        missing_ok: bool = False,
    ) -> None:
        if ".copyback-backup." in Path(path).name:
            raise OSError("backup cleanup blocked after the rollback clone was taken")
        original_rmtree(path, containment_root=containment_root, missing_ok=missing_ok)

    monkeypatch.setattr(publisher_module, "rmtree_no_follow", fail_backup_cleanup_after_the_clone)

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert [tree["status"] for tree in mirror["trees"]] == ["rolled_back", "skipped"]
    assert "rollback_error" not in mirror
    # The clone really is what landed: byte-for-byte the tree as it stood before
    # this run, not the `fresh` bytes the run promoted.
    assert _tree_bytes(copyback_root / prcp_key) == primed_bytes
    assert stat.S_IMODE((copyback_root / prcp_key).stat().st_mode) == 0o2775
    assert stat.S_IMODE(cycle_dir.stat().st_mode) == 0o2775


def test_copyback_canonical_precip_failed_rollback_is_recorded_not_raised(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    prcp_key = _prcp_tree_key("gfs", COMPACT_TIME)
    moved_aside = copyback_root / "canonical" / "gfs" / COMPACT_TIME / "moved_aside"

    def sabotage_promoted_tree() -> None:
        # rmtree_no_follow refuses a symlinked tree root, so the mirror's own
        # rollback fails for real -- no monkeypatching of the rollback helper.
        promoted = copyback_root / prcp_key
        if promoted.is_dir() and not promoted.is_symlink():
            os.rename(promoted, moved_aside)
            promoted.symlink_to(moved_aside)

    _fail_grid_writes(monkeypatch, copyback_root, before_raise=sabotage_promoted_tree)

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert mirror["error_type"] == "OSError"
    assert mirror["rollback_error_type"] == "SafeFilesystemError"
    assert "symlink" in mirror["rollback_error"]
    # The rollback raised, so nothing here can establish the promoted tree's
    # destination state -- `copied` would be a claim about the disk that no code
    # made true. It becomes `rollback_unknown`; the never-attempted tree stays
    # `pending`.
    assert [tree["status"] for tree in mirror["trees"]] == ["rollback_unknown", "pending"]
    assert "file_count" not in mirror
    # Third payload shape, third redaction check: the rollback keys
    # (`rollback_error`, `rollback_error_type`) appear nowhere else, so the `ok`
    # and `failed` cases above cannot cover them.
    assert "[redacted]" not in json.dumps(redact_payload(mirror))


def _seed_extra_canonical_grid(
    publisher: TilePublisher,
    *,
    storage_source: str = "gfs",
    grid_id: str = "gfs_0p50",
) -> None:
    """A second grid tree, so the mirror plans three trees instead of two."""

    payload = json.dumps({"grid_id": grid_id, "nx": 2, "ny": 2}).encode("utf-8")
    publisher.object_store.write_bytes_atomic(f"{_grid_tree_key(storage_source, grid_id)}/grid.json", payload)


def test_copyback_canonical_precip_partly_failed_rollback_reports_no_tree_as_copied(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A rollback that undid one tree and failed on another may claim neither.

    `_rollback_qdown_copyback_batch` collects per-entry errors and raises once at
    the end, so the caller cannot tell the undone tree from the stuck one. Here
    the prcp tree really is removed from disk while the first grid tree's
    rollback fails; reporting prcp as `copied` would be evidence for a state the
    code never established.
    """

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    _seed_extra_canonical_grid(publisher)
    prcp_key = _prcp_tree_key("gfs", COMPACT_TIME)
    first_grid_key = _grid_tree_key("gfs", "gfs_0p25")
    moved_aside = copyback_root / "canonical" / "gfs" / "grid" / "moved_aside"

    def sabotage_first_grid() -> None:
        # Only THIS tree's rollback fails: rmtree_no_follow refuses a symlinked
        # root. The prcp tree's rollback is left able to succeed.
        promoted = copyback_root / first_grid_key
        if promoted.is_dir() and not promoted.is_symlink():
            os.rename(promoted, moved_aside)
            promoted.symlink_to(moved_aside)

    # Plan order is [prcp, grid/gfs_0p25, grid/gfs_0p50]: the first two promote,
    # the third blows the batch up.
    _fail_grid_writes(
        monkeypatch,
        copyback_root,
        before_raise=sabotage_first_grid,
        key_marker="/grid/gfs_0p50",
    )

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert mirror["error_type"] == "OSError"
    assert mirror["rollback_error_type"] == "SafeFilesystemError"
    assert [(tree["object_key"], tree["status"]) for tree in mirror["trees"]] == [
        (prcp_key, "rollback_unknown"),
        (first_grid_key, "rollback_unknown"),
        (_grid_tree_key("gfs", "gfs_0p50"), "pending"),
    ]
    # The prcp tree WAS undone -- it is gone from disk -- so `copied` would have
    # been false for it as well as for the tree that stayed.
    assert not (copyback_root / prcp_key).exists()
    assert "copied" not in [tree["status"] for tree in mirror["trees"]]
    assert "file_count" not in mirror


def test_copyback_canonical_precip_mirrors_ifs_under_upper_case_storage_source(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    payloads = _seed_canonical_precip(
        publisher,
        storage_source="IFS",
        grid_id="ifs_0p25",
        leads=(0, 3, 6),
    )

    # Lower case in, upper case on disk: the entry point normalizes what the
    # caller hands it, so passing "IFS" here would test nothing.
    mirror = publisher.copyback_canonical_precip("ifs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "ok"
    assert mirror["storage_source"] == "IFS"
    assert mirror["file_count"] == 4
    assert [tree["object_key"] for tree in mirror["trees"]] == [
        _prcp_tree_key("IFS", COMPACT_TIME),
        _grid_tree_key("IFS", "ifs_0p25"),
    ]
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload
    assert (copyback_root / _grid_tree_key("IFS", "ifs_0p25") / "grid.json").exists()
    # Case-exact via readdir: `.exists()` would pass on a case-insensitive
    # filesystem (macOS) even if the mirror had written `canonical/ifs`.
    assert sorted(entry.name for entry in (copyback_root / "canonical").iterdir()) == ["IFS"]
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_skips_when_copyback_root_is_the_object_store_root(
    tmp_path: Any,
) -> None:
    publisher = _publisher(tmp_path, object_store_copyback_root=tmp_path / "object-store")
    _seed_canonical_precip(publisher, leads=(3, 6))

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror == {
        "root": str(Path(publisher.object_store.root)),
        "storage_source": "gfs",
        "cycle": COMPACT_TIME,
        "status": "skipped",
        "reason": "copyback_root_matches_object_store_root",
    }


def test_copyback_canonical_precip_skips_alias_root_reporting_one_filesystem_identity(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Two different path strings, one filesystem identity (#2061): skipped, nothing written.

    Under a resolved-path string comparison the pair reads as two disjoint
    roots and the canonical trees get mirrored onto the alias.
    """

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    copyback_root.mkdir()
    assert copyback_root.resolve() != Path(publisher.object_store.root).resolve()
    _inject_alias_identity(monkeypatch, Path(publisher.object_store.root), copyback_root)

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror == {
        "root": str(copyback_root.resolve()),
        "storage_source": "gfs",
        "cycle": COMPACT_TIME,
        "status": "skipped",
        "reason": "copyback_root_matches_object_store_root",
    }
    # The guard precedes the batch lock: no `canonical/`, no lock file.
    assert list(copyback_root.iterdir()) == []


@pytest.mark.parametrize("cycle", ["20260905", "abcdefghij"])
def test_copyback_canonical_precip_rejects_a_cycle_that_is_not_a_ten_digit_token(
    tmp_path: Any,
    cycle: str,
) -> None:
    """`_CANONICAL_CYCLE_DIR_RE` is `^\\d{10}$`: anything else fails before any root is touched.

    The source tree for the bad token is seeded complete, so a looser pattern
    would carry the call all the way to an `ok` mirror.
    """

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, cycle=cycle, leads=(3, 6))

    mirror = publisher.copyback_canonical_precip("gfs", cycle)

    assert mirror == {
        "root": str(copyback_root),
        "status": "failed",
        "error": f"Unsupported canonical precipitation cycle directory: {cycle!r}",
        "error_type": "ValueError",
    }
    assert not copyback_root.exists()


def test_copyback_canonical_precip_error_message_names_the_canonical_product_label(tmp_path: Any) -> None:
    """The canonical tree label reaches operators through a real refusal message (#2061)."""

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    prcp_key = _prcp_tree_key("gfs", COMPACT_TIME)
    prcp_dir = Path(publisher.object_store.root) / prcp_key
    (prcp_dir / "linked.nc").symlink_to(prcp_dir / f"gfs_{COMPACT_TIME}_prcp_rate_or_amount_f003.nc")

    mirror = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert mirror is not None
    assert mirror["status"] == "failed"
    assert mirror["error"] == f"Canonical precipitation product entry must not be a symlink: {prcp_key}/linked.nc"


# --------------------------------------------------------------------------- #
# The q_down publish path itself (#2068). The mirror call site is gone from
# `_publish_qdown_from_database`, so a publish produces no `precip_mirror`
# lineage key and no `canonical/` tree -- with or without a copyback root.
# --------------------------------------------------------------------------- #
def test_publish_qdown_without_copyback_root_records_no_precip_mirror(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    _seed_run_products(publisher, "run-a")
    _seed_canonical_precip(publisher, leads=(3, 6))

    result = _publish_with_canonical_precip(publisher)

    assert result.status == "published"
    # Unconditional since #2068 removed the call site, and kept for the next
    # line: this is the only coverage anywhere that an unconfigured copyback
    # root also leaves `object_store_copyback` out of a q_down lineage.
    assert "precip_mirror" not in result.lineage
    assert "object_store_copyback" not in result.lineage


def test_publish_qdown_does_not_mirror_canonical_precip(tmp_path: Any) -> None:
    """#2068 removal oracle: a q_down publish is not a precipitation mirror.

    Every precondition the removed call site needed is met here -- a copyback
    root is configured and the canonical source tree is seeded complete -- so
    before the removal this publish mirrored `canonical/` and reported it under
    `lineage["precip_mirror"]`. Both assertions therefore bite on their own.
    """

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    _seed_canonical_precip(publisher, leads=(3, 6))

    result = _publish_with_canonical_precip(publisher)

    assert result.status == "published"
    assert "precip_mirror" not in result.lineage
    assert not (copyback_root / "canonical").exists()
    # The removal took out one call site and nothing else: the q_down copyback
    # earlier in the same publish still runs, still reports, and still lands.
    assert "object_store_copyback" in result.lineage
    _assert_qdown_copyback_intact(copyback_root)


# --------------------------------------------------------------------------- #
# #2034: the public entry point the DB-free forecast terminal stage calls, and
# the sanitizer-proof discriminator its receipt needs. `missing_path` is an
# absolute path, and the pipeline_event outlet renders every `*_path` key as
# `[local-path]`, so the two absent-source states would otherwise be
# byte-identical in a receipt.
# --------------------------------------------------------------------------- #
def test_copyback_canonical_precip_public_method_mirrors_without_a_database(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    payloads = _seed_canonical_precip(publisher)

    summary = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert publisher.database_url == ""
    assert summary is not None
    assert summary["status"] == "ok"
    assert summary["file_count"] == 57
    assert summary["storage_source"] == "gfs"
    assert summary["cycle"] == COMPACT_TIME
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload
    _assert_no_copyback_residue(copyback_root)


def test_copyback_canonical_precip_public_method_returns_none_without_a_copyback_root(tmp_path: Any) -> None:
    publisher = _publisher(tmp_path)
    _seed_canonical_precip(publisher, leads=(3, 6))

    assert publisher.copyback_canonical_precip("gfs", COMPACT_TIME) is None


def test_copyback_canonical_precip_absent_prcp_tree_reports_a_relative_object_key(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    # `leads=()` writes grid.json but no `.nc`, so the prcp tree never exists.
    _seed_canonical_precip(publisher, leads=())
    assert not (Path(publisher.object_store.root) / _prcp_tree_key("gfs", COMPACT_TIME)).exists()

    summary = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert summary is not None
    assert summary["status"] == "failed"
    assert summary["missing_path"] == str(Path(publisher.object_store.root) / _prcp_tree_key("gfs", COMPACT_TIME))
    assert summary["missing_object_key"] == _prcp_tree_key("gfs", COMPACT_TIME)
    assert not summary["missing_object_key"].startswith("/")


def test_copyback_canonical_precip_absent_grid_dir_reports_a_distinguishable_object_key(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6), write_grid_json=False)
    shutil.rmtree(Path(publisher.object_store.root) / "canonical/gfs/grid")

    summary = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert summary is not None
    assert summary["status"] == "failed"
    assert summary["missing_object_key"] == "canonical/gfs/grid"
    assert summary["missing_object_key"] != _prcp_tree_key("gfs", COMPACT_TIME)
    assert not summary["missing_object_key"].startswith("/")


def test_copyback_canonical_precip_absent_grid_json_reports_its_own_object_key(tmp_path: Any) -> None:
    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6), write_grid_json=False)

    summary = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert summary is not None
    assert summary["status"] == "failed"
    assert summary["missing_object_key"] == f"{_grid_tree_key('gfs', 'gfs_0p25')}/grid.json"


def test_copyback_canonical_precip_error_record_carries_no_object_key(tmp_path: Any) -> None:
    """`missing_object_key` rides with `missing_path`, so it is absent wherever that is."""

    copyback_root = tmp_path / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    prcp_dir = Path(publisher.object_store.root) / _prcp_tree_key("gfs", COMPACT_TIME)
    (prcp_dir / "linked.nc").symlink_to(prcp_dir / f"gfs_{COMPACT_TIME}_prcp_rate_or_amount_f003.nc")

    summary = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert summary is not None
    assert summary["status"] == "failed"
    assert summary["error_type"] == "SafeFilesystemError"
    assert "missing_object_key" not in summary
    assert "missing_path" not in summary


# Boundary: the copyback helper whitelist gained exactly two canonical shapes and
# must not have loosened the `runs/` or `forcing/` shapes it already accepted.
@pytest.mark.parametrize(
    "key",
    [
        "runs/run-a",
        FORCING_KEY,
        f"canonical/gfs/{COMPACT_TIME}/prcp_rate_or_amount",
        "canonical/IFS/grid/ifs_0p25",
    ],
)
def test_copyback_tree_key_whitelist_accepts_supported_shapes(tmp_path: Any, key: str) -> None:
    publisher = _publisher(tmp_path)

    assert _object_tree_root_path(publisher.object_store, key) == Path(publisher.object_store.root) / key
    # The temp spelling must round-trip: _copyback_collected_object_tree feeds
    # _copyback_temp_tree_key() straight back into _object_tree_root_path().
    temp_key = _copyback_temp_tree_key(key)
    assert temp_key != key
    assert _object_tree_root_path(publisher.object_store, temp_key).parent == (
        Path(publisher.object_store.root) / key
    ).parent


@pytest.mark.parametrize(
    "key",
    [
        "runs/run-a/output",
        "runs",
        "forcing/gfs/2024060112/basin-1",
        "forcing/gfs/2024060112/basin-1/model-1/extra",
        # arbitrary canonical/** stays unsupported
        f"canonical/gfs/{COMPACT_TIME}/t2m",
        f"canonical/gfs/{COMPACT_TIME}",
        f"canonical/gfs/{COMPACT_TIME}/prcp_rate_or_amount/nested",
        "canonical/gfs/notacycle/prcp_rate_or_amount",
        "canonical/gfs/grid",
        "canonical/gfs/grid/gfs_0p25/grid.json",
        "canonical/gfs/2024060112/prcp_rate_or_amount_other",
        # right shape, but a segment `_SAFE_ID_RE` rejects (#2061)
        f"canonical/.hidden/{COMPACT_TIME}/prcp_rate_or_amount",
        "canonical/gfs/grid/.hidden",
    ],
)
def test_copyback_tree_key_whitelist_rejects_unsupported_shapes(tmp_path: Any, key: str) -> None:
    publisher = _publisher(tmp_path)

    with pytest.raises(ValueError):
        _object_tree_root_path(publisher.object_store, key)
    with pytest.raises(ValueError):
        _copyback_temp_tree_key(key)


# --------------------------------------------------------------------------- #
# #2035: the copyback batch mutex (Weakness A) and the traversal widening
# (Weakness B).
#
# Weakness A's window is `_replace_directory_tree_for_qdown_batch`'s
# `rename-to-backup` -> `promote` gap, which has no function call inside it, so
# the competitor is injected by wrapping `os.replace` and keying on the backup
# name. `flock` is per open file description, so two threads that each open the
# lock file do contend and the rows are deterministic without subprocesses.
#
# `os.umask` is process-global: every umask row sets and restores it in a
# `try/finally` and this module must not be run under xdist.
# --------------------------------------------------------------------------- #
def _seed_canonical_precip_sized(
    publisher: TilePublisher,
    *,
    body: bytes,
    storage_source: str = "gfs",
    cycle: str = COMPACT_TIME,
    grid_id: str = "gfs_0p25",
    leads: tuple[int, ...] = (3, 6),
) -> dict[str, bytes]:
    """Seed a canonical cycle whose payload SIZES identify the writer.

    Two writers mirroring byte-identical trees would make the second one plan a
    `trees_already_mirrored` skip, which is not the race under test: the plan
    compares `(name, size)` pairs.
    """

    payloads: dict[str, bytes] = {}
    prcp_key = _prcp_tree_key(storage_source, cycle)
    for lead in leads:
        key = f"{prcp_key}/{storage_source}_{cycle}_prcp_rate_or_amount_f{lead:03d}.nc"
        publisher.object_store.write_bytes_atomic(key, body)
        payloads[key] = body
    grid_key = _grid_tree_key(storage_source, grid_id)
    grid_payload = json.dumps({"grid_id": grid_id, "body": body.decode()}).encode("utf-8")
    publisher.object_store.write_bytes_atomic(f"{grid_key}/grid.json", grid_payload)
    payloads[f"{grid_key}/grid.json"] = grid_payload
    return payloads


def _seed_qdown_run_without_a_database(publisher: TilePublisher, run_id: str = "run-a") -> dict[str, Any]:
    """Seed one run + its forcing package and return the run mapping the lane reads.

    `_copyback_qdown_products` only reads forcing metadata off the run mapping,
    so the q_down lane is drivable without the sqlite schema harness.
    """

    _seed_run_products(publisher, run_id)
    output_key = f"{FORCING_KEY}/forcing.tsd.forc"
    manifest = {"forcing_version_id": "forcing-1", "files": [{"role": "tsd_forc", "uri": output_key}]}
    manifest_bytes = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    publisher.object_store.write_bytes_atomic(output_key, b"forcing-bytes\n")
    publisher.object_store.write_bytes_atomic(f"{FORCING_KEY}/forcing_package.json", manifest_bytes)
    checksum = sha256(manifest_bytes).hexdigest()
    return {
        "run_id": run_id,
        "source_id": SOURCE_ID,
        "cycle_time": CYCLE_TIME,
        "basin_version_id": "basin-1",
        "model_id": "model-1",
        "forcing_version_id": "forcing-1",
        "forcing_package_uri": f"{FORCING_KEY}/",
        "forcing_checksum": checksum,
        "forcing_lineage": {
            "forcing_package_manifest_uri": f"{FORCING_KEY}/forcing_package.json",
            "forcing_package_manifest_checksum": checksum,
            "output_files": manifest["files"],
        },
    }


def _competing_publishers(tmp_path: Path) -> tuple[TilePublisher, TilePublisher, Path]:
    """Two writers with distinct source roots sharing one copyback root."""

    copyback_root = tmp_path / "shared-object-store"
    first = TilePublisher(
        workspace_root=tmp_path / "workspace-a",
        object_store_root=tmp_path / "object-store-a",
        object_store_copyback_root=copyback_root,
    )
    second = TilePublisher(
        workspace_root=tmp_path / "workspace-b",
        object_store_root=tmp_path / "object-store-b",
        object_store_copyback_root=copyback_root,
    )
    return first, second, copyback_root


def test_copyback_batch_mutex_blocks_a_competitor_inside_the_backup_to_promote_window(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E2: publisher x publisher, competitor injected at `:2380`->`:2382`.

    Pre-change the second writer entered that window, saw no target, promoted,
    recorded `backup_dir=None` and reported `ok`; the first writer's promote then
    hit `ENOTEMPTY` and `_restore_copyback_backup` `rmtree`d the competitor's
    just-promoted tree before restoring its own stale backup. The competitor had
    already reported success for content that no longer existed.
    """

    writer_a, writer_b, copyback_root = _competing_publishers(Path(tmp_path))
    _seed_canonical_precip_sized(writer_a, body=b"A" * 32)
    payloads_b = _seed_canonical_precip_sized(writer_b, body=b"B" * 64)

    # Pre-race content at the destination, so writer A takes a real backup.
    prcp_key = _prcp_tree_key("gfs", COMPACT_TIME)
    pre_race = copyback_root / prcp_key / "pre-race.nc"
    pre_race.parent.mkdir(parents=True)
    pre_race.write_bytes(b"pre-race")

    main_thread = threading.current_thread()
    in_window = threading.Event()
    competitor_finished = threading.Event()
    competitor_ran_inside_window: list[bool] = []
    summary_b: list[dict[str, Any]] = []
    real_replace = os.replace

    def gated_replace(src: Any, dst: Any, **kwargs: Any) -> None:
        real_replace(src, dst, **kwargs)
        if (
            threading.current_thread() is main_thread
            and ".copyback-backup." in str(dst)
            and not in_window.is_set()
        ):
            in_window.set()
            # In the fixed build the competitor is blocked on the mutex and this
            # wait expires; pre-change it completes a whole batch in here.
            competitor_ran_inside_window.append(competitor_finished.wait(timeout=2))

    def run_competitor() -> None:
        assert in_window.wait(timeout=10)
        result = writer_b.copyback_canonical_precip("gfs", COMPACT_TIME)
        assert result is not None
        summary_b.append(result)
        competitor_finished.set()

    thread = threading.Thread(target=run_competitor)
    thread.start()
    monkeypatch.setattr(os, "replace", gated_replace)
    summary_a = writer_a.copyback_canonical_precip("gfs", COMPACT_TIME)
    monkeypatch.undo()
    thread.join(timeout=30)

    assert not thread.is_alive()
    assert competitor_ran_inside_window == [False], "the competitor entered the promote window"
    assert summary_a is not None and summary_a["status"] == "ok"
    assert summary_b[0]["status"] == "ok"
    # Both reported truthfully: the destination holds the LAST writer's complete
    # tree, and the writer that reported `ok` for it still owns every byte.
    for key, payload in payloads_b.items():
        assert (copyback_root / key).read_bytes() == payload
    assert not pre_race.exists()
    _assert_no_copyback_residue(copyback_root)


def test_copyback_batch_rollback_never_removes_another_writers_committed_tree(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E4, the batch-scope discriminator: a PER-TREE lock fails this row.

    A promotes `prcp` into an empty slot, so its rollback entry records
    `backup_dir=None` -- "I found nothing here, so removing what is here restores
    the world". That claim only holds while no other writer can commit into the
    slot in the meantime. With a per-tree lock A would release after `prcp`, B
    would commit into it, and A's later failure on `grid` would delete B's tree.

    **Two gates, because one is not enough.** The first gate (in
    `_replace_directory_tree_for_qdown_batch`) only discriminates a per-tree lock
    placed *inside* that helper. A per-tree lock wrapping the loop-body call site
    (`publisher.py:1357-1362`) puts this gate's own wait inside the lock, so the
    gate reads `[False]` and stops discriminating; what would remain is a race
    between A's rollback -- which runs in the `except` handler, outside any
    per-tree lock -- and B's promote. The second gate closes that: A's batch
    rollback waits for the competitor first, so under a per-tree lock B *has*
    committed into `prcp` before A's `backup_dir is None` branch runs and the
    terminal `read_bytes()` assertion fails deterministically. Under the batch
    mutex B is still blocked, so this wait simply expires.
    """

    writer_a, writer_b, copyback_root = _competing_publishers(Path(tmp_path))
    _seed_canonical_precip_sized(writer_a, body=b"A" * 32)
    payloads_b = _seed_canonical_precip_sized(writer_b, body=b"B" * 64)

    main_thread = threading.current_thread()
    prcp_promoted = threading.Event()
    competitor_finished = threading.Event()
    competitor_ran_between_trees: list[bool] = []
    summary_b: list[dict[str, Any]] = []
    real_replace_tree = publisher_module._replace_directory_tree_for_qdown_batch

    def gated_replace_tree(temp_dir: Path, target_dir: Path, *, containment_root: Path) -> Any:
        if threading.current_thread() is not main_thread:
            return real_replace_tree(temp_dir, target_dir, containment_root=containment_root)
        if target_dir.name != "prcp_rate_or_amount":
            # A fails on the SECOND tree of its own batch, after `prcp` is committed.
            raise OSError("injected failure on the grid tree")
        entry = real_replace_tree(temp_dir, target_dir, containment_root=containment_root)
        assert entry.backup_dir is None, "the prcp slot must have been empty for this row"
        prcp_promoted.set()
        competitor_ran_between_trees.append(competitor_finished.wait(timeout=2))
        return entry

    real_rollback = publisher_module._rollback_qdown_copyback_batch
    competitor_ran_before_rollback: list[bool] = []

    def gated_rollback(rollback_log: Any, *, containment_root: Path) -> Any:
        if threading.current_thread() is main_thread:
            # Give a per-tree-locked build every chance to lose: wait for B to
            # commit into `prcp` before running the `backup_dir is None` branch.
            competitor_ran_before_rollback.append(competitor_finished.wait(timeout=2))
        return real_rollback(rollback_log, containment_root=containment_root)

    def run_competitor() -> None:
        assert prcp_promoted.wait(timeout=10)
        result = writer_b.copyback_canonical_precip("gfs", COMPACT_TIME)
        assert result is not None
        summary_b.append(result)
        competitor_finished.set()

    thread = threading.Thread(target=run_competitor)
    thread.start()
    monkeypatch.setattr(publisher_module, "_replace_directory_tree_for_qdown_batch", gated_replace_tree)
    monkeypatch.setattr(publisher_module, "_rollback_qdown_copyback_batch", gated_rollback)
    summary_a = writer_a.copyback_canonical_precip("gfs", COMPACT_TIME)
    monkeypatch.undo()
    thread.join(timeout=30)

    assert not thread.is_alive()
    assert competitor_ran_between_trees == [False], "the competitor committed inside A's batch"
    assert competitor_ran_before_rollback == [False], "the competitor committed before A's batch rollback"
    assert summary_a is not None and summary_a["status"] == "failed"
    assert summary_b[0]["status"] == "ok"
    # B reported `ok`; every byte B claims must still be there.
    for key, payload in payloads_b.items():
        assert (copyback_root / key).read_bytes() == payload
    _assert_no_copyback_residue(copyback_root)


def test_qdown_copyback_lock_timeout_propagates_out_of_publish_qdown_cycle(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E14: `PublishError` with the distinct code, not swallowed and not rewrapped.

    `publish_qdown_cycle:199-200` re-raises `PublishError` unchanged and only
    absorbs `SQLAlchemyError | OSError | ValueError`; the batch handler at
    `:1093` rewraps every non-`PublishError` as `OBJECT_STORE_COPYBACK_FAILED`,
    which is why the acquire sits outside it.
    """

    copyback_root = Path(tmp_path) / "shared-object-store"
    copyback_root.mkdir(parents=True)
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    run = _seed_qdown_run_without_a_database(publisher)
    monkeypatch.setenv(COPYBACK_LOCK_TIMEOUT_ENV, "0.2")

    with copyback_batch_lock(copyback_root, timeout_seconds=10):
        with pytest.raises(PublishError) as error_info:
            publisher._copyback_qdown_products([run])

    assert error_info.value.error_code == "OBJECT_STORE_COPYBACK_LOCK_TIMEOUT"
    # No unlocked promote: the destination tree was never created.
    assert not (copyback_root / "runs" / "run-a").exists()


def test_qdown_copyback_lock_timeout_survives_the_public_publish_entry_points_handler(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The `except (SQLAlchemyError, OSError, ValueError)` arm must not catch it."""

    copyback_root = Path(tmp_path) / "shared-object-store"
    copyback_root.mkdir(parents=True)
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    error = PublishError("OBJECT_STORE_COPYBACK_LOCK_TIMEOUT", "timed out")

    def failing_copyback(_runs: Any) -> None:
        raise error

    monkeypatch.setattr(publisher, "_copyback_qdown_products", failing_copyback)
    monkeypatch.setattr(publisher, "database_url", "sqlite://")
    monkeypatch.setattr(
        publisher,
        "_publish_qdown_from_database",
        lambda _session, _cycle_id: publisher._copyback_qdown_products([]),
    )

    with pytest.raises(PublishError) as error_info:
        publisher.publish_qdown_cycle(CYCLE_ID)

    assert error_info.value.error_code == "OBJECT_STORE_COPYBACK_LOCK_TIMEOUT"
    assert error_info.value is error


def test_canonical_copyback_lock_timeout_is_reported_through_the_summary(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The canonical lane never raises at its caller; it records `failed`."""

    copyback_root = Path(tmp_path) / "shared-object-store"
    copyback_root.mkdir(parents=True)
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    monkeypatch.setenv(COPYBACK_LOCK_TIMEOUT_ENV, "0.2")

    with copyback_batch_lock(copyback_root, timeout_seconds=10):
        summary = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert summary is not None
    assert summary["status"] == "failed"
    assert summary["error_type"] == "CopybackLockTimeout"
    # No unlocked promote and no half-written tree.
    assert not (copyback_root / "canonical").exists()


def _poison_the_batch_lock_file(copyback_root: Path) -> Path:
    """Leave a real tamper at the lock path: mode `0o644`, refused, never repaired.

    A base `CopybackLockError` -- not a `CopybackLockTimeout` -- is what the
    identity assertion raises for it, which is exactly the class each lane's
    second `except` arm exists to map. Narrowing either arm to
    `CopybackLockTimeout` lets a bare `CopybackLockError` escape while every
    timeout test stays green, so this needs its own row per mapping site.
    """

    copyback_root.mkdir(parents=True, exist_ok=True)
    lock_file = copyback_root / COPYBACK_BATCH_LOCK_NAME
    lock_file.write_bytes(b"")
    os.chmod(lock_file, 0o644)
    return lock_file


def test_qdown_copyback_unsafe_lock_file_raises_the_distinct_unsafe_code(
    tmp_path: Any,
) -> None:
    """F4/`OBJECT_STORE_COPYBACK_LOCK_UNSAFE`: a tampered lock file is not a busy one."""

    copyback_root = Path(tmp_path) / "shared-object-store"
    lock_file = _poison_the_batch_lock_file(copyback_root)
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    run = _seed_qdown_run_without_a_database(publisher)

    with pytest.raises(PublishError) as error_info:
        publisher._copyback_qdown_products([run])

    assert error_info.value.error_code == "OBJECT_STORE_COPYBACK_LOCK_UNSAFE"
    assert error_info.value.error_code != "OBJECT_STORE_COPYBACK_LOCK_TIMEOUT"
    # No unlocked promote, and the tampered file is refused rather than repaired.
    assert not (copyback_root / "runs" / "run-a").exists()
    assert stat.S_IMODE(lock_file.stat().st_mode) == 0o644


def test_qdown_copyback_unsafe_lock_survives_the_public_publish_entry_points_handler(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`publish_qdown_cycle:201-202` must not swallow the unsafe code either."""

    copyback_root = Path(tmp_path) / "shared-object-store"
    _poison_the_batch_lock_file(copyback_root)
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    run = _seed_qdown_run_without_a_database(publisher)
    monkeypatch.setattr(publisher, "database_url", "sqlite://")
    monkeypatch.setattr(
        publisher,
        "_publish_qdown_from_database",
        lambda _session, _cycle_id: publisher._copyback_qdown_products([run]),
    )

    with pytest.raises(PublishError) as error_info:
        publisher.publish_qdown_cycle(CYCLE_ID)

    assert error_info.value.error_code == "OBJECT_STORE_COPYBACK_LOCK_UNSAFE"


def test_run_products_copyback_unsafe_lock_file_raises_the_distinct_unsafe_code(
    tmp_path: Any,
) -> None:
    """The sibling lane maps through the same `_copyback_batch_mutex` arms."""

    copyback_root = Path(tmp_path) / "shared-object-store"
    _poison_the_batch_lock_file(copyback_root)
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")

    with pytest.raises(PublishError) as error_info:
        publisher._copyback_run_products(["run-a"])

    assert error_info.value.error_code == "OBJECT_STORE_COPYBACK_LOCK_UNSAFE"
    assert not (copyback_root / "runs" / "run-a").exists()


def test_canonical_copyback_unsafe_lock_file_is_reported_through_the_summary(
    tmp_path: Any,
) -> None:
    """The canonical lane reports rather than raises, so the discriminator is `error_type`.

    It does not go through `_copyback_batch_mutex`: it acquires directly inside
    its own `try:` so the `except Exception` at `publisher.py:1301` turns the
    refusal into a `failed` receipt. The base class must still be visible as
    something other than a timeout.
    """

    copyback_root = Path(tmp_path) / "shared-object-store"
    _poison_the_batch_lock_file(copyback_root)
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))

    summary = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert summary is not None
    assert summary["status"] == "failed"
    assert summary["error_type"] == "CopybackLockError"
    assert summary["error_type"] != "CopybackLockTimeout"
    assert not (copyback_root / "canonical").exists()


@pytest.mark.parametrize("lane", ["canonical", "qdown", "run_products"])
def test_a_zero_write_skip_path_creates_no_lock_file(tmp_path: Any, lane: str) -> None:
    """E15: acquisition happens after the identity guard, not merely after the prepare."""

    object_store_root = Path(tmp_path) / "object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=object_store_root)
    run = _seed_qdown_run_without_a_database(publisher)
    _seed_canonical_precip(publisher, leads=(3, 6))

    if lane == "canonical":
        summary = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)
    elif lane == "qdown":
        summary = publisher._copyback_qdown_products([run])
    else:
        summary = publisher._copyback_run_products(["run-a"])

    assert summary is not None
    assert summary["status"] == "skipped"
    assert summary["reason"] == "copyback_root_matches_object_store_root"
    lock_files = sorted(str(path) for path in object_store_root.rglob(COPYBACK_BATCH_LOCK_NAME))
    assert lock_files == []


@pytest.mark.parametrize("umask_value", [0o027, 0o022, 0o002])
def test_canonical_copyback_leaves_every_level_it_created_traversable(
    tmp_path: Any,
    umask_value: int,
) -> None:
    """E6/E7 (AC3): asserted level by level, including the run that creates the root.

    `safe_fs` passes an explicit `0o755` to `os.mkdir`, which the umask masks and
    which it deliberately never `chmod`s afterwards (#1513); under `umask 027`
    every one of these levels used to land `0o750` and node-27's reader account
    lost traversal of the whole chain.

    Two modes since #2100, and which level gets which is the point: the
    traversal levels the lane does not own stay `0o755`, while the three
    directories it does own -- `<cycle>/` and the two trees it copies -- are
    `0o2775`, so node-27's retention account can *delete* a mirrored cycle and
    not merely traverse it. Both are explicit, so neither moves with the umask.
    """

    copyback_root = Path(tmp_path) / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    assert not copyback_root.exists(), "this run must be what creates the root"

    previous_umask = os.umask(umask_value)
    try:
        summary = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)
    finally:
        os.umask(previous_umask)

    assert summary is not None and summary["status"] == "ok"
    traversal_levels = [
        copyback_root,
        copyback_root / "canonical",
        copyback_root / "canonical" / "gfs",
        copyback_root / "canonical" / "gfs" / "grid",
    ]
    mirror_levels = [
        copyback_root / "canonical" / "gfs" / COMPACT_TIME,
        copyback_root / "canonical" / "gfs" / COMPACT_TIME / "prcp_rate_or_amount",
        copyback_root / "canonical" / "gfs" / "grid" / "gfs_0p25",
    ]
    landed = {
        str(path): oct(stat.S_IMODE(path.stat().st_mode)) for path in traversal_levels + mirror_levels
    }
    assert landed == {
        **{str(path): "0o755" for path in traversal_levels},
        **{str(path): "0o2775" for path in mirror_levels},
    }
    # No created level carries an other-write bit at any of the umasks, and the
    # group-write bit reaches the lane's own levels and nothing else.
    assert all(stat.S_IMODE(path.stat().st_mode) & 0o002 == 0 for path in traversal_levels + mirror_levels)
    assert all(stat.S_IMODE(path.stat().st_mode) & 0o022 == 0 for path in traversal_levels)
    mirrored_files = sorted(
        path for path in (copyback_root / "canonical").rglob("*") if path.is_file()
    )
    assert mirrored_files, "the mirror must have landed files for the file mode to mean anything"
    assert {str(path): oct(stat.S_IMODE(path.stat().st_mode)) for path in mirrored_files} == {
        str(path): "0o644" for path in mirrored_files
    }


def _a_second_group_of_this_process(path: Path) -> int | None:
    """A gid this process belongs to that is NOT `path`'s current group, or None.

    `os.chown(path, -1, gid)` is permitted for an unprivileged caller only for a
    group it is a member of, and the kernel drops the setgid bit of a `chmod`
    for the same reason -- so the gid the mirror is asked to propagate has to
    come from `os.getgroups()`.
    """

    current = path.stat().st_gid
    return next((gid for gid in os.getgroups() if gid != current), None)


def test_canonical_copyback_trees_take_the_source_roots_group(tmp_path: Any) -> None:
    """#2100 D3: the mirror inherits `canonical/<S>/`'s group, it never imposes one.

    Production needs `<cycle>/` and `prcp_rate_or_amount/` to end up in gid 1107
    (`nwmuser`, shared by the compute role's writer and node-27's retention account)
    without the publisher naming any gid: the lane sets `0o2775` and the *group*
    comes from the swept `canonical/<S>/` above it.

    Deterministic on both platforms, by two different mechanisms. A new
    directory takes its parent's gid unconditionally on macOS and only under a
    setgid parent on Linux -- and every parent here carries the bit by the time
    its child is created, `<cycle>/` because the lane asserts the mode before
    the temp tree is made. The `.nc` files follow the same rule one level down,
    where the setgid parent is the *temp tree root*, not `<cycle>/`: the lane
    asserts the mode on it right after the traversal helper created (and, at
    `0o755`, de-setgid'ed) it, before the first byte is written.
    """

    if os.geteuid() == 0:
        pytest.skip("root may chown to any group, so an inherited gid would prove nothing")
    copyback_root = Path(tmp_path) / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    source_root = copyback_root / "canonical" / "gfs"
    source_root.mkdir(parents=True)
    shared_gid = _a_second_group_of_this_process(source_root)
    if shared_gid is None:
        pytest.skip("this process belongs to a single group, so no foreign gid can be propagated")
    try:
        os.chown(source_root, -1, shared_gid)
    except PermissionError:
        pytest.skip("this environment refuses os.chown to a supplementary group")
    # The swept production shape of `canonical/<S>/`, reproduced exactly.
    os.chmod(source_root, 0o2775)
    if stat.S_IMODE(source_root.stat().st_mode) != 0o2775:
        pytest.skip("the kernel dropped the setgid bit on the seeded source root")

    summary = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert summary is not None and summary["status"] == "ok"
    cycle_dir = source_root / COMPACT_TIME
    prcp_dir = cycle_dir / "prcp_rate_or_amount"
    owned = {
        str(path): (oct(stat.S_IMODE(path.stat().st_mode)), path.stat().st_gid)
        for path in (cycle_dir, prcp_dir)
    }
    assert owned == {str(path): ("0o2775", shared_gid) for path in (cycle_dir, prcp_dir)}
    mirrored_files = sorted(prcp_dir.glob("*.nc"))
    assert len(mirrored_files) == 2
    assert {
        str(path): (oct(stat.S_IMODE(path.stat().st_mode)), path.stat().st_gid)
        for path in mirrored_files
    } == {str(path): ("0o644", shared_gid) for path in mirrored_files}


def test_canonical_copyback_converges_a_pre_existing_cycle_directory(tmp_path: Any) -> None:
    """#2100 D3/D6: a copy converges `<cycle>/`, a skip deliberately does not.

    The cycles mirrored by the pre-#2100 producer sit at `0o755`. The lane
    asserts the mode on `<cycle>/` whether or not this call created it, so
    re-mirroring one heals it -- but only when a tree actually needs copying.
    A cycle whose destination is already identical is `skipped` whole before
    phase 2 runs and keeps its `0o755`, which is exactly why the runbook's
    post-deploy re-sweep is load-bearing rather than decorative.
    """

    copyback_root = Path(tmp_path) / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    primed = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)
    assert primed is not None and primed["status"] == "ok"
    cycle_dir = copyback_root / "canonical" / "gfs" / COMPACT_TIME
    prcp_dir = cycle_dir / "prcp_rate_or_amount"
    # The pre-#2100 shape of an already mirrored cycle.
    os.chmod(prcp_dir, 0o755)
    os.chmod(cycle_dir, 0o755)

    identical = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert identical is not None and identical["status"] == "skipped"
    assert identical["reason"] == "trees_already_mirrored"
    assert stat.S_IMODE(cycle_dir.stat().st_mode) == 0o755
    assert stat.S_IMODE(prcp_dir.stat().st_mode) == 0o755

    # Now make the destination differ, so the tree is copied and the lane runs.
    stale = prcp_dir / f"gfs_{COMPACT_TIME}_prcp_rate_or_amount_f003.nc"
    stale.write_bytes(b"stale")

    remirrored = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert remirrored is not None and remirrored["status"] == "ok"
    assert stat.S_IMODE(cycle_dir.stat().st_mode) == 0o2775
    assert stat.S_IMODE(prcp_dir.stat().st_mode) == 0o2775
    assert stale.read_bytes() == f"prcp:gfs:{COMPACT_TIME}:003".encode("utf-8")


def test_qdown_copyback_leaves_every_level_it_created_traversable_under_umask_027(
    tmp_path: Any,
) -> None:
    """The same rule on the `runs/` and `forcing/` lanes, root included."""

    copyback_root = Path(tmp_path) / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    run = _seed_qdown_run_without_a_database(publisher)
    assert not copyback_root.exists()

    previous_umask = os.umask(0o027)
    try:
        summary = publisher._copyback_qdown_products([run])
    finally:
        os.umask(previous_umask)

    assert summary is not None and summary["status"] == "copied"
    levels = (
        copyback_root,
        copyback_root / "runs",
        copyback_root / "runs" / "run-a",
        copyback_root / "forcing",
        copyback_root / "forcing" / "gfs",
        copyback_root / "forcing" / "gfs" / COMPACT_TIME,
        copyback_root / "forcing" / "gfs" / COMPACT_TIME / "basin-1",
    )
    for level in levels:
        assert stat.S_IMODE(level.stat().st_mode) == 0o755, level


def _batch_lock_is_held(copyback_root: Path) -> bool:
    """True when this root's batch flock cannot be taken by a fresh descriptor.

    `flock` is per open file description, so a second fd opened here contends
    with the one the lane under test holds exactly as another process would.
    Raw `os.open`/`fcntl` rather than `acquire_copyback_batch_lock`, because
    this probe must answer only "is the lock held right now", with no deadline
    wait and no identity re-assertion of its own.
    """

    fd = os.open(copyback_root / COPYBACK_BATCH_LOCK_NAME, os.O_RDWR)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def test_run_products_copyback_lock_timeout_raises_the_distinct_timeout_code(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E19, run-products lane x timeout code.

    The sibling has no production caller today, which is exactly why the two
    lanes are allowed to drift: only the unsafe arm of `_copyback_batch_mutex`
    was pinned here, so a lane that stopped routing its timeout through that
    contextmanager would have kept every existing row green.
    """

    copyback_root = Path(tmp_path) / "shared-object-store"
    copyback_root.mkdir(parents=True)
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    monkeypatch.setenv(COPYBACK_LOCK_TIMEOUT_ENV, "0.2")

    with copyback_batch_lock(copyback_root, timeout_seconds=10):
        with pytest.raises(PublishError) as error_info:
            publisher._copyback_run_products(["run-a"])

    assert error_info.value.error_code == "OBJECT_STORE_COPYBACK_LOCK_TIMEOUT"
    assert error_info.value.error_code != "OBJECT_STORE_COPYBACK_LOCK_UNSAFE"
    # No unlocked promote: the destination tree was never created.
    assert not (copyback_root / "runs" / "run-a").exists()


def test_run_products_copyback_leaves_every_level_it_created_traversable_under_umask_027(
    tmp_path: Any,
) -> None:
    """E19, run-products lane x traversal widening, root included."""

    copyback_root = Path(tmp_path) / "shared-object-store"
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    assert not copyback_root.exists(), "this run must be what creates the root"

    previous_umask = os.umask(0o027)
    try:
        summary = publisher._copyback_run_products(["run-a"])
    finally:
        os.umask(previous_umask)

    assert summary is not None and summary["status"] == "copied"
    levels = (
        copyback_root,
        copyback_root / "runs",
        copyback_root / "runs" / "run-a",
    )
    for level in levels:
        assert stat.S_IMODE(level.stat().st_mode) == 0o755, level


def test_run_products_copyback_holds_the_batch_mutex_across_every_tree_it_promotes(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E19, run-products lane x mutex **span** (round-5 G1).

    Span was pinned lane by lane and this one was missed: run-tree in
    `d4de6cb2`, q_down and canonical in `fe779674` (round 2), the canonical
    backfill script in `a09f7fd0` (round-4 finding C1). Deleting this lane's
    mutex outright already reddened two tests, so *acquisition* was pinned; an
    acquire-then-release-then-promote build left all 164 green, so span was
    not. This lane has no
    `_commit_qdown_copyback_batch` to probe -- it promotes through
    `_replace_directory_tree_no_follow` once per run and restores its own
    backup inline -- so the probe sits at the promote itself, and two runs are
    seeded so the "SHALL NOT be released between the individual tree
    promotions of one batch" half is measured too, not just the first promote.
    """

    copyback_root = Path(tmp_path) / "shared-object-store"
    copyback_root.mkdir(parents=True)
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_run_products(publisher, "run-a")
    _seed_run_products(publisher, "run-b")
    held_during: list[bool] = []
    real_replace = publisher_module._replace_directory_tree_no_follow

    def probing_replace(temp_dir: Path, target_dir: Path, *, containment_root: Path) -> None:
        held_during.append(_batch_lock_is_held(copyback_root))
        return real_replace(temp_dir, target_dir, containment_root=containment_root)

    monkeypatch.setattr(publisher_module, "_replace_directory_tree_no_follow", probing_replace)

    summary = publisher._copyback_run_products(["run-a", "run-b"])

    assert summary is not None and summary["status"] == "copied"
    # One promote per run, and the mutex held at both -- the second is what
    # rules out a release between the trees of one batch.
    assert held_during == [True, True]
    assert (copyback_root / "runs" / "run-a").is_dir()
    assert (copyback_root / "runs" / "run-b").is_dir()


def test_qdown_copyback_holds_the_batch_mutex_through_commit_and_rollback(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E19, q_down lane x "held through commit" and x "held through rollback".

    The `with self._copyback_batch_mutex(...)` at `publisher.py:1042` lexically
    encloses the batch `try/except`, so both properties are structural today --
    and nothing asserted either of them, which is how round 2 found the same
    hole one lane over. `_commit_qdown_copyback_batch` is made to probe and then
    fail, so the SAME run also drives the `except` handler's
    `_rollback_qdown_copyback_batch`; a build that released the mutex anywhere
    inside that region flips one of the two probes.
    """

    copyback_root = Path(tmp_path) / "shared-object-store"
    copyback_root.mkdir(parents=True)
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    run = _seed_qdown_run_without_a_database(publisher)
    held_during: dict[str, bool] = {}
    real_rollback = publisher_module._rollback_qdown_copyback_batch

    def probing_failing_commit(_rollback_log: Any, *, containment_root: Path) -> None:
        held_during["commit"] = _batch_lock_is_held(copyback_root)
        raise safe_fs_module.SafeFilesystemError("injected commit failure after the promote")

    def probing_rollback(rollback_log: Any, *, containment_root: Path) -> None:
        assert rollback_log, "the rollback must run with real promoted entries"
        held_during["rollback"] = _batch_lock_is_held(copyback_root)
        return real_rollback(rollback_log, containment_root=containment_root)

    monkeypatch.setattr(publisher_module, "_commit_qdown_copyback_batch", probing_failing_commit)
    monkeypatch.setattr(publisher_module, "_rollback_qdown_copyback_batch", probing_rollback)

    with pytest.raises(PublishError) as error_info:
        publisher._copyback_qdown_products([run])

    assert held_during == {"commit": True, "rollback": True}
    assert error_info.value.error_code == "OBJECT_STORE_COPYBACK_FAILED"
    # The rollback really undid the promote, so the window it ran in is the
    # destructive one the mutex has to cover.
    assert not (copyback_root / "runs" / "run-a").exists()


def test_canonical_copyback_holds_the_batch_mutex_through_its_commit(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E19, canonical lane x "held through commit".

    This lane does not use `_copyback_batch_mutex`: it calls
    `acquire_copyback_batch_lock` directly inside its own `try:` and releases in
    the method's `finally:` (`publisher.py:1308` / `:1413`), so the enclosure is
    a matched pair of statements rather than one `with`. The rollback half of
    the pair is pinned by
    `test_copyback_batch_rollback_never_removes_another_writers_committed_tree`'s
    second gate; this is the commit half.
    """

    copyback_root = Path(tmp_path) / "shared-object-store"
    copyback_root.mkdir(parents=True)
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))
    held_during: dict[str, bool] = {}
    real_commit = publisher_module._commit_qdown_copyback_batch

    def probing_commit(
        rollback_log: Any, *, containment_root: Path, directory_mode: int = 0o755
    ) -> None:
        assert rollback_log, "the commit must run with real promoted entries"
        held_during["commit"] = _batch_lock_is_held(copyback_root)
        # Forwarded, not dropped: this lane passes its own mode (#2100) and a
        # probe that swallowed it would leave the clone at the default.
        return real_commit(rollback_log, containment_root=containment_root, directory_mode=directory_mode)

    monkeypatch.setattr(publisher_module, "_commit_qdown_copyback_batch", probing_commit)

    summary = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert summary is not None and summary["status"] == "ok"
    assert held_during == {"commit": True}


def test_a_pre_existing_copyback_level_keeps_its_restrictive_mode(tmp_path: Any) -> None:
    """E9 in the publisher lane: #1513's "never fchmod an existing path" holds."""

    copyback_root = Path(tmp_path) / "shared-object-store"
    (copyback_root / "canonical").mkdir(parents=True)
    os.chmod(copyback_root / "canonical", 0o700)
    os.chmod(copyback_root, 0o700)
    publisher = _publisher(tmp_path, object_store_copyback_root=copyback_root)
    _seed_canonical_precip(publisher, leads=(3, 6))

    summary = publisher.copyback_canonical_precip("gfs", COMPACT_TIME)

    assert summary is not None and summary["status"] == "ok"
    assert stat.S_IMODE(copyback_root.stat().st_mode) == 0o700
    assert stat.S_IMODE((copyback_root / "canonical").stat().st_mode) == 0o700
    # The levels this call DID create are still widened.
    assert stat.S_IMODE((copyback_root / "canonical" / "gfs").stat().st_mode) == 0o755
