from __future__ import annotations

import json
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from packages.common.forcing_ts_render import FORCING_TABLE
from packages.common.object_store import LocalObjectStore, sha256_bytes
from packages.common.shud_forcing_contract import (
    CANONICAL_SHUD_FORCING_INDEX_BASENAME,
    CANONICAL_SHUD_FORCING_INDEX_MEMBER,
    LEGACY_SHUD_FORCING_INDEX_BASENAME,
    LEGACY_SHUD_FORCING_INDEX_MEMBER,
)
from scripts import create_qhh_shud_manifest as qhh_manifest
from services.orchestrator.chain import ForecastOrchestrator
from workers.model_registry import qhh_production_bootstrap

# M24 §5.1 diagnostic-retirement guardrail: QHH diagnostic scripts are RETAINED
# for manual debugging but MUST NOT be referenced/invoked by the production
# scheduler/chain cohort path (the generic daemon is the supported runner). This
# static scan enforces that boundary. The phase62 boundary also requires the
# backend-smoke shell to fail closed on the canonical active checkout: direct
# Python runs through the detached root's exact `.venv/bin/python`, and `uv run`
# remains only for `nhms-*`/dynamic forcing CLIs after the detached guard.
_QHH_DIAGNOSTIC_TOKENS = (
    "run_qhh_cycle",
    "run_qhh_continuous",
    "run_qhh_backend_smoke",
    "create_qhh_shud_manifest",
    "scripts/run_qhh_cycle.sh",
    "scripts/run_qhh_continuous.py",
    "scripts/run_qhh_backend_smoke.sh",
    "scripts/create_qhh_shud_manifest.py",
)


def _production_cohort_sources() -> list[Path]:
    """Recursively glob services/orchestrator production Python modules (the
    diagnostic scripts and this test file are NOT scanned — they contain the
    diagnostic basenames)."""
    return sorted(
        path
        for path in Path("services/orchestrator").rglob("*.py")
        if "__pycache__" not in path.parts
    )


def test_production_scheduler_does_not_invoke_qhh_diagnostic_scripts() -> None:
    sources = _production_cohort_sources()
    assert sources, "expected services/orchestrator production Python modules to scan"

    for source_path in sources:
        text = source_path.read_text(encoding="utf-8")
        for token in _QHH_DIAGNOSTIC_TOKENS:
            assert token not in text, (
                f"production cohort module {source_path} references diagnostic token "
                f"{token!r}; QHH scripts are diagnostic-only and must not be "
                "wired into the production scheduler/chain path (M24 §5.1)"
            )
        # The manifest builder must be the chain's own runtime-manifest assembly,
        # never an import of the diagnostic standalone builder.
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith(("import ", "from ")):
                assert "create_qhh_shud_manifest" not in stripped, (
                    f"production cohort module {source_path} imports the diagnostic "
                    "manifest builder (create_qhh_shud_manifest); production manifests "
                    "are assembled by services/orchestrator/chain.py (M24 §5.1)"
                )

    # Mirror the spec's "manifest builder is the chain" requirement: the production
    # runtime-manifest assembly stays in the chain cohort, not the diagnostic script.
    manifest_text = Path("services/orchestrator/chain_manifests.py").read_text(encoding="utf-8")
    assert "_build_forecast_runtime_manifest" in manifest_text
    assert ForecastOrchestrator._build_forecast_runtime_manifest.__name__ == "_build_forecast_runtime_manifest"


def test_backend_smoke_exports_package_version_before_seed_helpers() -> None:
    script = Path("scripts/run_qhh_backend_smoke.sh").read_text(encoding="utf-8")

    export_index = script.index('export QHH_PACKAGE_VERSION="$PACKAGE_VERSION"')
    seed_index = script.index("scripts/seed_qhh_shud_output_segments.py")

    assert export_index < seed_index


def test_run_qhh_cycle_keeps_ifs_horizon_cycle_specific_by_default() -> None:
    script = Path("scripts/run_qhh_cycle.sh").read_text(encoding="utf-8")

    assert 'export IFS_FORECAST_END_HOUR="${QHH_IFS_FORECAST_END_HOUR:-${IFS_FORECAST_END_HOUR:-168}}"' not in script
    assert "unset IFS_FORECAST_END_HOUR" in script


def test_slurm_sbatch_sources_filtered_env_file_before_cycle_script() -> None:
    script = Path("scripts/run_qhh_cycle.sbatch").read_text(encoding="utf-8")

    assert 'source "$QHH_SLURM_ENV_FILE"' in script
    assert script.index('source "$QHH_SLURM_ENV_FILE"') < script.index('exec "$ROOT_DIR/scripts/run_qhh_cycle.sh"')


def test_qhh_manifest_uri_helpers_use_configured_non_default_object_prefix(tmp_path: Path) -> None:
    store = LocalObjectStore(tmp_path, "s3://nhms-prod/qhh")

    assert qhh_manifest._directory_uri(store, "runs/run_1/output") == "s3://nhms-prod/qhh/runs/run_1/output/"
    assert qhh_manifest._model_package_uri(
        {"model_package_uri": "s3://nhms-prod/qhh/models/basins_qhh_shud/v1/package/"},
        store,
    ) == "s3://nhms-prod/qhh/models/basins_qhh_shud/v1/package/"
    with pytest.raises(ValueError, match="outside configured object store prefix|bucket does not match"):
        qhh_manifest._model_package_uri({"model_package_uri": "s3://nhms/models/bad/package/"}, store)


def test_qhh_manifest_rejects_db_model_package_uri_that_differs_from_published_version(tmp_path: Path) -> None:
    store = LocalObjectStore(tmp_path, "s3://nhms-prod/qhh")
    expected = qhh_manifest._directory_uri(store, "models/basins_qhh_shud/v0.0.1-qhh-smoke-lake2/package")

    with pytest.raises(RuntimeError, match="model_package_uri does not match"):
        qhh_manifest._validate_model_package_uri_matches_published(
            "s3://nhms-prod/qhh/models/basins_qhh_shud/v0.0.1-qhh-smoke/package/",
            expected,
        )


def test_qhh_manifest_accepts_db_package_checksum_that_matches_published_manifest() -> None:
    qhh_manifest._validate_model_package_checksum_matches_published(
        {"resource_profile": {"package_checksum": "package-sha-1"}},
        {"package_checksum": "package-sha-1"},
    )
    qhh_manifest._validate_model_package_checksum_matches_published(
        {"resource_profile": '{"package_checksum": "package-sha-1"}'},
        {"package_checksum": "package-sha-1"},
    )


def test_qhh_manifest_rejects_db_package_checksum_that_differs_from_published_manifest() -> None:
    with pytest.raises(RuntimeError, match="package_checksum does not match"):
        qhh_manifest._validate_model_package_checksum_matches_published(
            {"resource_profile": {"package_checksum": "stale-package-sha"}},
            {"package_checksum": "package-sha-1"},
        )


def test_qhh_manifest_validates_forcing_manifest_station_count_and_header(tmp_path: Path) -> None:
    store = LocalObjectStore(tmp_path)
    tsd_uri = "forcing/gfs/2026050700/basin_v1/demo_model/shud/qhh.tsd.forc"
    store.write_bytes_atomic(tsd_uri, b"2 20260507\nshud\n")
    manifest = {
        "station_count": 2,
        "files": [
            {
                "relative_path": "shud/qhh.tsd.forc",
                "uri": tsd_uri,
            }
        ],
        "lineage": {
            "station_signature": {
                "station_count": 2,
                "station_ids": ["qhh_forc_001", "qhh_forc_002"],
                "checksum": "station-checksum",
            }
        },
    }

    assert qhh_manifest._forcing_manifest_station_count(manifest) == 2
    qhh_manifest._validate_shud_forcing_header(manifest, store, 2)

    store.write_bytes_atomic(tsd_uri, b"1 20260507\nshud\n")
    with pytest.raises(RuntimeError, match="station header"):
        qhh_manifest._validate_shud_forcing_header(manifest, store, 2)

    store.write_bytes_atomic(tsd_uri, b"\xef\xbb\xbf")
    with pytest.raises(RuntimeError, match="station header is empty"):
        qhh_manifest._validate_shud_forcing_header(manifest, store, 2)


def _station_index_manifest(member: str, tsd_uri: str) -> dict:
    return {
        "station_count": 1,
        "files": [{"role": "shud_forcing", "relative_path": member, "uri": tsd_uri}],
        "lineage": {"station_signature": {"station_count": 1}},
    }


@pytest.mark.parametrize(
    ("member", "expected_source"),
    [
        (CANONICAL_SHUD_FORCING_INDEX_MEMBER, CANONICAL_SHUD_FORCING_INDEX_BASENAME),
        (LEGACY_SHUD_FORCING_INDEX_MEMBER, LEGACY_SHUD_FORCING_INDEX_BASENAME),
    ],
    ids=["canonical", "legacy"],
)
def test_qhh_manifest_accepts_either_station_index_member(
    tmp_path: Path,
    member: str,
    expected_source: str,
) -> None:
    """B10 (#1176): the builder mirrors the runtime contract (canonical or legacy),
    recording the identity it matched so ``station_source`` never contradicts it."""
    store = LocalObjectStore(tmp_path)
    tsd_uri = f"forcing/gfs/2026050700/basin_v1/demo_model/{member}"
    store.write_bytes_atomic(tsd_uri, b"1 20260507\n/data\nID Lon Lat X Y Z Filename\n1 100 30 1 1 1 f.csv\n")

    station_source = qhh_manifest._validate_shud_forcing_header(
        _station_index_manifest(member, tsd_uri), store, 1
    )

    assert station_source == expected_source


def test_qhh_manifest_rejects_both_station_index_members(tmp_path: Path) -> None:
    """B10 (#1176): canonical + legacy in one manifest is fail-closed."""
    store = LocalObjectStore(tmp_path)
    tsd_bytes = b"1 20260507\n/data\nID Lon Lat X Y Z Filename\n1 100 30 1 1 1 f.csv\n"
    canonical_uri = f"forcing/gfs/2026050700/basin_v1/demo_model/{CANONICAL_SHUD_FORCING_INDEX_MEMBER}"
    legacy_uri = f"forcing/gfs/2026050700/basin_v1/demo_model/{LEGACY_SHUD_FORCING_INDEX_MEMBER}"
    store.write_bytes_atomic(canonical_uri, tsd_bytes)
    store.write_bytes_atomic(legacy_uri, tsd_bytes)
    manifest = {
        "station_count": 1,
        "files": [
            {"role": "shud_forcing", "relative_path": CANONICAL_SHUD_FORCING_INDEX_MEMBER, "uri": canonical_uri},
            {"role": "shud_forcing", "relative_path": LEGACY_SHUD_FORCING_INDEX_MEMBER, "uri": legacy_uri},
        ],
        "lineage": {"station_signature": {"station_count": 1}},
    }

    with pytest.raises(RuntimeError, match="more than one SHUD station-index member") as exc_info:
        qhh_manifest._validate_shud_forcing_header(manifest, store, 1)

    assert CANONICAL_SHUD_FORCING_INDEX_MEMBER in str(exc_info.value)
    assert LEGACY_SHUD_FORCING_INDEX_MEMBER in str(exc_info.value)


def test_qhh_manifest_missing_station_index_member_names_both_identities(tmp_path: Path) -> None:
    """B10 (#1176): the absence error names both accepted identities."""
    store = LocalObjectStore(tmp_path)
    manifest = {
        "station_count": 1,
        "files": [{"role": "shud_forcing_csv", "relative_path": "shud/f.csv", "uri": "shud/f.csv"}],
        "lineage": {"station_signature": {"station_count": 1}},
    }

    with pytest.raises(RuntimeError, match="missing the SHUD station-index member") as exc_info:
        qhh_manifest._validate_shud_forcing_header(manifest, store, 1)

    assert CANONICAL_SHUD_FORCING_INDEX_MEMBER in str(exc_info.value)
    assert LEGACY_SHUD_FORCING_INDEX_MEMBER in str(exc_info.value)


def test_qhh_manifest_header_failure_names_the_resolved_member(tmp_path: Path) -> None:
    """B16 (#1176 round-1 V3-1): header failures name the member actually resolved
    (two failure wings carry no URI, so the member name is their only identity)."""
    store = LocalObjectStore(tmp_path)
    tsd_uri = f"forcing/gfs/2026050700/basin_v1/demo_model/{CANONICAL_SHUD_FORCING_INDEX_MEMBER}"
    manifest = _station_index_manifest(CANONICAL_SHUD_FORCING_INDEX_MEMBER, tsd_uri)

    store.write_bytes_atomic(tsd_uri, b"2 20260507\nshud\n")
    with pytest.raises(RuntimeError, match="station header") as count_mismatch:
        qhh_manifest._validate_shud_forcing_header(manifest, store, 1)
    assert str(count_mismatch.value).startswith(f"{CANONICAL_SHUD_FORCING_INDEX_BASENAME} station header")
    assert LEGACY_SHUD_FORCING_INDEX_BASENAME not in str(count_mismatch.value)

    store.write_bytes_atomic(tsd_uri, b"not-a-count 20260507\nshud\n")
    with pytest.raises(RuntimeError, match="station header count is invalid") as invalid_count:
        qhh_manifest._validate_shud_forcing_header(manifest, store, 1)
    assert str(invalid_count.value).startswith(f"{CANONICAL_SHUD_FORCING_INDEX_BASENAME} station header")

    store.write_bytes_atomic(tsd_uri, b"\xef\xbb\xbf")
    with pytest.raises(RuntimeError, match="station header is empty") as empty_header:
        qhh_manifest._validate_shud_forcing_header(manifest, store, 1)
    assert str(empty_header.value).startswith(f"{CANONICAL_SHUD_FORCING_INDEX_BASENAME} station header")


def test_run_qhh_cycle_validates_model_output_interval_before_shud_runtime() -> None:
    script = Path("scripts/run_qhh_cycle.sh").read_text(encoding="utf-8")

    assert "validate_model_output_interval()" in script
    assert "must evenly divide forecast window" in script
    assert script.index("\nvalidate_model_output_interval\n") < script.index("\nprepare_database_url\n")


def test_slurm_sbatch_cleans_filtered_env_file_after_sourcing() -> None:
    script = Path("scripts/run_qhh_cycle.sbatch").read_text(encoding="utf-8")

    assert "trap cleanup_slurm_env_file EXIT" in script
    assert 'rm -f -- "$QHH_SLURM_ENV_FILE"' in script
    assert script.index('source "$QHH_SLURM_ENV_FILE"') < script.index('exec "$ROOT_DIR/scripts/run_qhh_cycle.sh"')


def test_run_qhh_cycle_preserves_ifs_probe_failed_json_before_set_e_exit() -> None:
    script = Path("scripts/run_qhh_cycle.sh").read_text(encoding="utf-8")

    assert 'uv run nhms-ifs download --cycle-time "$CYCLE_TIME" | tee "$CYCLE_ROOT/download.stdout.json"' in script
    assert 'DOWNLOAD_EXIT="${PIPESTATUS[0]}"' in script
    assert 'if [[ "$DOWNLOAD_STATUS" == "probe_failed" || "$DOWNLOAD_STATUS" == "rate_limited" ]]; then' in script
    assert 'json_status "$STATE_FILE" "$DOWNLOAD_STATUS"' in script
    assert '"classifier=${DOWNLOAD_CLASSIFIER:-$DOWNLOAD_STATUS}"' in script
    assert 'exit 0' in script[script.index('if [[ "$DOWNLOAD_STATUS" == "probe_failed"') :]


def test_qhh_manifest_rejects_forcing_package_checksum_mismatch(tmp_path: Path) -> None:
    store = LocalObjectStore(tmp_path)
    manifest_uri = "forcing/gfs/2026050700/basin_v1/demo_model/forcing_package.json"
    store.write_bytes_atomic(manifest_uri, b'{"station_count":1}\n')

    with pytest.raises(RuntimeError, match="forcing_version checksum does not match"):
        qhh_manifest._validate_forcing_package_checksum_matches_db(
            {"checksum": "stale-db-checksum"},
            manifest_uri,
            store,
        )


def test_qhh_manifest_accepts_forcing_package_checksum_and_exports_file_evidence(tmp_path: Path) -> None:
    store = LocalObjectStore(tmp_path)
    manifest_uri = "forcing/gfs/2026050700/basin_v1/demo_model/forcing_package.json"
    tsd_uri = "forcing/gfs/2026050700/basin_v1/demo_model/shud/qhh.tsd.forc"
    tsd_content = b"1 20260507\n/data\nID Lon Lat X Y Z Filename\n1 100 30 1 1 1 forcing.csv\n"
    store.write_bytes_atomic(tsd_uri, tsd_content)
    package_manifest = {
        "station_count": 1,
        "files": [
            {
                "role": "shud_forcing",
                "relative_path": "shud/qhh.tsd.forc",
                "uri": tsd_uri,
                "checksum": sha256_bytes(tsd_content),
            }
        ],
        "lineage": {"station_signature": {"station_count": 1}},
    }
    package_content = json.dumps(package_manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")
    store.write_bytes_atomic(manifest_uri, package_content)

    checksum = qhh_manifest._validate_forcing_package_checksum_matches_db(
        {"checksum": sha256_bytes(package_content)},
        manifest_uri,
        store,
    )
    files = qhh_manifest._forcing_file_checksums(package_manifest)

    assert checksum == sha256_bytes(package_content)
    assert files == [
        {
            "role": "shud_forcing",
            "relative_path": "shud/qhh.tsd.forc",
            "uri": tsd_uri,
            "checksum": sha256_bytes(tsd_content),
        }
    ]


def test_seed_qhh_shud_output_segments_ignores_existing_output_rows_for_order_offset() -> None:
    sql = Path(qhh_production_bootstrap.__file__).read_text(encoding="utf-8")

    assert "COALESCE(properties_json->>'shud_output_river', 'false') <> 'true'" in sql


def test_qhh_manifest_helper_does_not_hard_code_default_nhms_object_prefix(tmp_path: Path) -> None:
    manifest_script = Path("scripts/create_qhh_shud_manifest.py").read_text(encoding="utf-8")
    store = LocalObjectStore(tmp_path, "")

    assert 'os.getenv("OBJECT_STORE_PREFIX", "")' in manifest_script
    assert '"s3://nhms"' not in manifest_script
    assert qhh_manifest._directory_uri(store, "runs/run_1/output") == "runs/run_1/output/"


def test_run_qhh_cycle_registry_ready_requires_published_package_manifest_match() -> None:
    script = Path("scripts/run_qhh_cycle.sh").read_text(encoding="utf-8")

    assert 'uv run python - "$MODEL_ID" "$PACKAGE_MANIFEST"' in script
    assert "existing_uri == incoming_uri and existing_checksum == incoming_checksum" in script


def test_local_pg_start_logs_redacted_database_url_and_url_command_prints_full_url() -> None:
    script = Path("scripts/local_pg.sh").read_text(encoding="utf-8")
    start_body = script[script.index("start() {") : script.index("\nstop() {")]
    url_body = script[script.index("\nurl() {") : script.index('\ncase "${1:-start}"')]

    assert "redacted_database_url()" in script
    assert 'log "DATABASE_URL=$(redacted_database_url)"' in start_body
    assert 'log "DATABASE_URL=$(cat "$ROOT_DIR/.pgdata/qhh-smoke.database-url")"' not in script
    assert '-v app_password="$APP_PASSWORD"' not in script
    assert "redacted_database_url" not in url_body
    # #3438: url prints the full URL only after it checked that the helper's own
    # instance runs and that its postmaster.pid port and listen address are
    # $PGPORT and $PGLISTEN.
    guard = (
        "  require_bins\n",
        "  if ! own_instance_running; then\n",
        '  running_port="$(own_instance_port)"\n',
        '  if [[ "$running_port" != "$PGPORT" ]]; then\n',
        '  running_listen="$(own_instance_listen)"\n',
        '  if [[ "$running_listen" != "$PGLISTEN" ]]; then\n',
        "  database_url\n",
    )
    positions = [url_body.index(fragment) for fragment in guard]
    assert positions == sorted(positions), (
        "url() must check the own instance, its port and its listen address before database_url"
    )
    assert url_body.count("database_url") == 1


_LOCAL_PG_SCRIPT = Path("scripts/local_pg.sh")
_LOCAL_PG_BASH = shutil.which("bash") or "/bin/bash"
# Coreutils local_pg.sh calls; the sandbox PATH holds only these and the stubs.
_LOCAL_PG_TOOLS = ("dirname", "sed", "mkdir", "chmod", "mktemp", "mv")
_LOCAL_PG_TEST_PORT = "55441"
_BARE_PYTHON_COMMAND = re.compile(
    r"(?:^|[;&|(`]|\$\(|\b(?:then|do|else|exec|command|env|time)\s)\s*python[0-9.]*(?=\s|$|\))"
)


def test_local_pg_default_port_is_not_the_node27_production_port() -> None:
    script = _LOCAL_PG_SCRIPT.read_text(encoding="utf-8")

    assert 'PGPORT="${PGPORT:-55440}"' in script
    assert "55432" not in script


def test_local_pg_has_no_bare_python_invocation() -> None:
    # The pattern looks at command position, so the exact interpreter path and
    # "$PYTHON" itself do not trip it, while a bare python launch does.
    assert _BARE_PYTHON_COMMAND.search('  python - "$PGLISTEN" <<\'PY\'')
    assert _BARE_PYTHON_COMMAND.search('x="$(python3 -c pass)"')
    assert _BARE_PYTHON_COMMAND.search("true && python -")
    assert not _BARE_PYTHON_COMMAND.search('  "$PYTHON" -I - "$PGLISTEN" <<\'PY\'')
    assert not _BARE_PYTHON_COMMAND.search('PYTHON="$ROOT_DIR/.venv/bin/python"')

    script = _LOCAL_PG_SCRIPT.read_text(encoding="utf-8")
    commands = [line for line in script.splitlines() if not line.lstrip().startswith("#")]
    assert not [line for line in commands if _BARE_PYTHON_COMMAND.search(line)]
    assert "uv run" not in script
    assert 'PYTHON="$ROOT_DIR/.venv/bin/python"' in script
    assert '"$PYTHON" -I - "$PGLISTEN" <<\'PY\'' in script
    assert '"$PYTHON" -I - "$PGDATA/postgresql.conf"' in script
    assert script.count('"$PYTHON" -I - ') == 2
    require_at = script.index("require_python() {")
    require_body = script[require_at : script.index("\n}\n", require_at)]
    assert 'if [[ ! -x "$PYTHON" ]]; then' in require_body
    assert "exit 2" in require_body
    init_body = script[script.index("init() {") : script.index("\nstart() {")]
    assert init_body.index("require_python") < init_body.index("guard_remote_listen") < init_body.index("mkdir -p")
    # start refuses a non-loopback listen and a foreign server before init writes anything.
    start_body = script[script.index("start() {") : script.index("\nstop() {")]
    start_order = ("require_python", "guard_remote_listen", "refuse_foreign_server", "  init\n")
    positions = [start_body.index(step) for step in start_order]
    assert positions == sorted(positions)


def _local_pg_sandbox(
    tmp_path: Path, *, pg_ctl_status: int, bins: bool = True, python: bool = False
) -> tuple[Path, dict[str, str], Path]:
    """A copy of local_pg.sh under tmp_path/repo (so ROOT_DIR is the temp tree),
    stub PostgreSQL binaries that log their argv, and a clean environment."""
    repo = tmp_path / "repo"
    script = repo / "scripts" / "local_pg.sh"
    script.parent.mkdir(parents=True)
    shutil.copy(_LOCAL_PG_SCRIPT, script)
    call_log = tmp_path / "calls.log"
    call_log.write_text("", encoding="utf-8")

    prefix = tmp_path / "pg-runtime"
    (prefix / "bin").mkdir(parents=True)
    if bins:
        log_line = f'printf \'%s\\n\' "$(basename_of "$0") $*" >> "{call_log}"\n'
        header = "#!/bin/bash\nbasename_of() { printf '%s' \"${1##*/}\"; }\n" + log_line
        stubs = {
            "pg_ctl": (
                'for arg in "$@"; do\n'
                '  if [[ "$arg" == status ]]; then\n'
                f"    if [[ {pg_ctl_status} == 0 ]]; then echo 'pg_ctl: server is running (PID: 4242)';"
                " else echo 'pg_ctl: no server running'; fi\n"
                f"    exit {pg_ctl_status}\n"
                "  fi\n"
                "done\n"
                "exit 0\n"
            ),
            "initdb": (
                'if [[ "$1" == -D ]]; then\n'
                '  printf \'16\\n\' > "$2/PG_VERSION"\n'
                '  printf \'port = 5432\\n\' > "$2/postgresql.conf"\n'
                '  printf \'local all all trust\\n\' > "$2/pg_hba.conf"\n'
                "fi\n"
                "exit 0\n"
            ),
            "createdb": "exit 0\n",
            "psql": "exit 0\n",
        }
        for name, body in stubs.items():
            stub = prefix / "bin" / name
            stub.write_text(header + body, encoding="utf-8")
            stub.chmod(0o755)

    tools = tmp_path / "tools"
    tools.mkdir()
    for tool in _LOCAL_PG_TOOLS:
        found = shutil.which(tool)
        assert found, f"{tool} is not on PATH"
        (tools / tool).symlink_to(found)

    if python:
        (repo / ".venv" / "bin").mkdir(parents=True)
        (repo / ".venv" / "bin" / "python").symlink_to(sys.executable)

    env = {"PATH": str(tools), "HOME": str(tmp_path), "LC_ALL": "C", "PG_PREFIX": str(prefix)}
    return script, env, call_log


def _local_pg_pgdata(
    repo: Path, *, running_port: str, running_listen: str = "127.0.0.1", conf_port: str | None = None
) -> Path:
    """The helper's PGDATA with a hand-written postmaster.pid in the PostgreSQL >= 10
    layout (src/include/utils/pidfile.h): line 4 = port, line 6 = first listen address."""
    pgdata = repo / ".pgdata" / "qhh-smoke"
    pgdata.mkdir(parents=True)
    (pgdata / "postmaster.pid").write_text(
        f"4242\n{pgdata}\n1764000000\n{running_port}\n{repo / '.pgsocket'}\n{running_listen}\n  55001 3\nready   \n",
        encoding="utf-8",
    )
    if conf_port is not None:
        (pgdata / "PG_VERSION").write_text("16\n", encoding="utf-8")
        (pgdata / "postgresql.conf").write_text(f"port = {conf_port}\n", encoding="utf-8")
        (pgdata / "pg_hba.conf").write_text("local all all trust\n", encoding="utf-8")
    return pgdata


def _run_local_pg(script: Path, env: dict[str, str], command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [_LOCAL_PG_BASH, str(script), command],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def _local_pg_calls(call_log: Path) -> list[str]:
    return call_log.read_text(encoding="utf-8").splitlines()


def _free_loopback_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.mark.parametrize("listen", ["127.0.0.1", "localhost"])
def test_local_pg_url_prints_url_only_for_own_instance_on_pgport(tmp_path: Path, listen: str) -> None:
    script, env, _ = _local_pg_sandbox(tmp_path, pg_ctl_status=0)
    # PostgreSQL records the listen_addresses entry verbatim on line 6, so a
    # 'localhost' instance carries 'localhost' there.
    _local_pg_pgdata(script.parents[1], running_port=_LOCAL_PG_TEST_PORT, running_listen=listen)
    env["PGPORT"] = _LOCAL_PG_TEST_PORT
    env["PGLISTEN"] = listen

    completed = _run_local_pg(script, env, "url")

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == f"postgresql://nhms:nhms_dev@{listen}:{_LOCAL_PG_TEST_PORT}/nhms\n"


def test_local_pg_url_fails_without_running_own_instance(tmp_path: Path) -> None:
    script, env, _ = _local_pg_sandbox(tmp_path, pg_ctl_status=3)
    env["PGPORT"] = _LOCAL_PG_TEST_PORT

    completed = _run_local_pg(script, env, "url")

    assert completed.returncode != 0
    assert completed.stdout == ""
    assert "[local-pg] no helper instance is running" in completed.stderr
    assert "start" in completed.stderr


def test_local_pg_url_fails_when_own_instance_runs_on_another_port(tmp_path: Path) -> None:
    script, env, _ = _local_pg_sandbox(tmp_path, pg_ctl_status=0)
    _local_pg_pgdata(script.parents[1], running_port="55499")
    env["PGPORT"] = _LOCAL_PG_TEST_PORT

    completed = _run_local_pg(script, env, "url")

    assert completed.returncode != 0
    assert completed.stdout == ""
    assert f"runs on port 55499, not PGPORT={_LOCAL_PG_TEST_PORT}" in completed.stderr


def test_local_pg_url_fails_when_own_instance_listens_on_another_address(tmp_path: Path) -> None:
    # #3438 review: an instance started with PGLISTEN=127.0.0.2 must not yield a
    # 127.0.0.1 URL for a caller that set only PGPORT.
    script, env, _ = _local_pg_sandbox(tmp_path, pg_ctl_status=0)
    _local_pg_pgdata(script.parents[1], running_port=_LOCAL_PG_TEST_PORT, running_listen="127.0.0.2")
    env["PGPORT"] = _LOCAL_PG_TEST_PORT

    completed = _run_local_pg(script, env, "url")

    assert completed.returncode != 0
    assert completed.stdout == ""
    assert "listens on 127.0.0.2, not PGLISTEN=127.0.0.1" in completed.stderr


def test_local_pg_url_fails_without_postgres_binaries(tmp_path: Path) -> None:
    script, env, _ = _local_pg_sandbox(tmp_path, pg_ctl_status=0, bins=False)
    _local_pg_pgdata(script.parents[1], running_port=_LOCAL_PG_TEST_PORT)
    env["PGPORT"] = _LOCAL_PG_TEST_PORT

    completed = _run_local_pg(script, env, "url")

    assert completed.returncode != 0
    assert completed.stdout == ""
    assert "[local-pg] missing initdb under" in completed.stderr


def test_local_pg_url_uses_default_port_55440_without_pgport(tmp_path: Path) -> None:
    script, env, _ = _local_pg_sandbox(tmp_path, pg_ctl_status=0)
    _local_pg_pgdata(script.parents[1], running_port="55440")
    assert "PGPORT" not in env

    completed = _run_local_pg(script, env, "url")

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == "postgresql://nhms:nhms_dev@127.0.0.1:55440/nhms\n"


@pytest.mark.parametrize("listen", ["127.0.0.1", "localhost"])
def test_local_pg_start_refuses_port_served_by_foreign_server(tmp_path: Path, listen: str) -> None:
    script, env, call_log = _local_pg_sandbox(tmp_path, pg_ctl_status=3, python=True)
    repo = script.parents[1]
    env["PGLISTEN"] = listen

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        env["PGPORT"] = str(server.getsockname()[1])
        completed = _run_local_pg(script, env, "start")

    assert completed.returncode != 0
    assert "already accepts connections from a server this helper did not start" in completed.stderr
    calls = _local_pg_calls(call_log)
    assert not [call for call in calls if call.startswith("initdb")]
    assert not [call for call in calls if call.startswith("pg_ctl") and call.split()[-1] == "start"]
    assert not [call for call in calls if call.startswith("psql")]
    for created in (".pgdata", ".pgsocket", ".pglogs"):
        assert not (repo / created).exists(), f"start created {created} before refusing"


def test_local_pg_start_refuses_own_instance_on_another_port(tmp_path: Path) -> None:
    script, env, call_log = _local_pg_sandbox(tmp_path, pg_ctl_status=0, python=True)
    pgdata = _local_pg_pgdata(script.parents[1], running_port="55499", conf_port="55499")
    env["PGPORT"] = _LOCAL_PG_TEST_PORT

    completed = _run_local_pg(script, env, "start")

    assert completed.returncode != 0
    assert f"runs on port 55499, not PGPORT={_LOCAL_PG_TEST_PORT}" in completed.stderr
    assert "stop" in completed.stderr
    assert not [call for call in _local_pg_calls(call_log) if call.startswith("psql")]
    assert (pgdata / "postgresql.conf").read_text(encoding="utf-8") == "port = 55499\n"


def test_local_pg_start_refuses_own_instance_on_another_listen_address(tmp_path: Path) -> None:
    script, env, call_log = _local_pg_sandbox(tmp_path, pg_ctl_status=0, python=True)
    pgdata = _local_pg_pgdata(
        script.parents[1], running_port=_LOCAL_PG_TEST_PORT, running_listen="127.0.0.2", conf_port=_LOCAL_PG_TEST_PORT
    )
    env["PGPORT"] = _LOCAL_PG_TEST_PORT

    completed = _run_local_pg(script, env, "start")

    assert completed.returncode != 0
    assert "listens on 127.0.0.2, not PGLISTEN=127.0.0.1" in completed.stderr
    assert "stop" in completed.stderr
    assert not [call for call in _local_pg_calls(call_log) if call.startswith("psql")]
    assert (pgdata / "postgresql.conf").read_text(encoding="utf-8") == f"port = {_LOCAL_PG_TEST_PORT}\n"


def test_local_pg_start_is_idempotent_when_own_instance_runs_on_pgport(tmp_path: Path) -> None:
    script, env, call_log = _local_pg_sandbox(tmp_path, pg_ctl_status=0, python=True)
    repo = script.parents[1]

    # The test holds the port, so the foreign-server probe WOULD connect: only the
    # own-instance branch may let start through.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
        server.bind(("127.0.0.1", 0))
        server.listen(8)
        port = str(server.getsockname()[1])
        _local_pg_pgdata(repo, running_port=port, conf_port=port)
        env["PGPORT"] = port
        completed = _run_local_pg(script, env, "start")

    assert completed.returncode == 0, completed.stderr
    assert "[local-pg] already running" in completed.stdout
    calls = _local_pg_calls(call_log)
    assert not [call for call in calls if call.startswith("initdb")]
    assert not [call for call in calls if call.startswith("pg_ctl") and call.split()[-1] == "start"]
    assert [call for call in calls if call.startswith("psql") and f"-p {port}" in call]
    url_file = repo / ".pgdata" / "qhh-smoke.database-url"
    assert url_file.read_text(encoding="utf-8") == f"postgresql://nhms:nhms_dev@127.0.0.1:{port}/nhms\n"


def test_local_pg_start_refuses_without_exact_interpreter(tmp_path: Path) -> None:
    script, env, call_log = _local_pg_sandbox(tmp_path, pg_ctl_status=3, python=False)
    env["PGPORT"] = str(_free_loopback_port())

    completed = _run_local_pg(script, env, "start")

    assert completed.returncode == 2
    assert "[local-pg] BLOCKED: no exact .venv/bin/python interpreter" in completed.stderr
    assert not [call for call in _local_pg_calls(call_log) if call.startswith("initdb")]
    assert not (script.parents[1] / ".pgdata").exists()


def test_local_pg_start_initializes_and_starts_on_free_pgport(tmp_path: Path) -> None:
    script, env, call_log = _local_pg_sandbox(tmp_path, pg_ctl_status=3, python=True)
    repo = script.parents[1]
    port = str(_free_loopback_port())
    env["PGPORT"] = port

    completed = _run_local_pg(script, env, "start")

    assert completed.returncode == 0, completed.stderr
    calls = _local_pg_calls(call_log)
    assert [call for call in calls if call.startswith("initdb")]
    pg_ctl_starts = [call for call in calls if call.startswith("pg_ctl") and call.split()[-1] == "start"]
    assert [call for call in pg_ctl_starts if f"-p {port}" in call]
    assert [call for call in calls if call.startswith("psql") and f"-p {port}" in call]
    pgdata = repo / ".pgdata" / "qhh-smoke"
    assert f"port = {port}\n" in (pgdata / "postgresql.conf").read_text(encoding="utf-8")
    url_file = repo / ".pgdata" / "qhh-smoke.database-url"
    assert url_file.read_text(encoding="utf-8") == f"postgresql://nhms:nhms_dev@127.0.0.1:{port}/nhms\n"
    assert f"[local-pg] DATABASE_URL=postgresql://nhms:****@127.0.0.1:{port}/nhms" in completed.stdout


def test_run_qhh_cycle_stops_when_local_pg_url_fails(tmp_path: Path) -> None:
    script = Path("scripts/run_qhh_cycle.sh").read_text(encoding="utf-8")
    body = script[script.index("prepare_database_url() {") : script.index("\nrequire_database() {")]

    # A plain assignment carries the command substitution's exit status into
    # `set -e`; `export X="$(...)"` / `local X="$(...)"` / `|| ...` would mask it.
    assert '  export DATABASE_URL\n  DATABASE_URL="$(./scripts/local_pg.sh url)"\n' in body
    assert body.count("local_pg.sh url") == 1
    assert "set -euo pipefail\n" in script
    assert "\nprepare_database_url\nrequire_database\n" in script

    helper = tmp_path / "scripts" / "local_pg.sh"
    helper.parent.mkdir()
    helper.write_text(
        '#!/bin/bash\nif [[ "$1" == url ]]; then\n'
        '  if [[ -n "${STUB_URL:-}" ]]; then printf \'%s\\n\' "$STUB_URL"; exit 0; fi\n'
        "  exit 1\nfi\nexit 0\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)
    harness = tmp_path / "harness.sh"
    harness.write_text(
        "set -euo pipefail\nlog() { :; }\n"
        + body
        + "\nprepare_database_url\nprintf 'reached DATABASE_URL=%s\\n' \"$DATABASE_URL\"\n",
        encoding="utf-8",
    )

    def run(extra: dict[str, str]) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [_LOCAL_PG_BASH, str(harness)],
            cwd=tmp_path,
            env={"PATH": "/usr/bin:/bin", **extra},
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )

    for auto_start in ("0", "1"):
        failed = run({"QHH_AUTO_START_PG": auto_start})
        assert failed.returncode != 0
        assert "reached" not in failed.stdout

    control = run({"QHH_AUTO_START_PG": "0", "STUB_URL": "postgresql://u:p@127.0.0.1:55441/nhms"})
    assert control.returncode == 0, control.stderr
    assert control.stdout == "reached DATABASE_URL=postgresql://u:p@127.0.0.1:55441/nhms\n"


def test_local_pg_database_url_file_is_created_private_without_real_postgres() -> None:
    script = Path("scripts/local_pg.sh").read_text(encoding="utf-8")
    start_body = script[script.index("start() {") : script.index("\nstop() {")]
    init_body = script[script.index("init() {") : script.index("\nstart() {")]

    assert 'mkdir -p "$ROOT_DIR/.pgdata" "$PGDATA" "$PGSOCKET_DIR" "$PGLOG_DIR"' in init_body
    assert 'chmod 700 "$ROOT_DIR/.pgdata" "$PGDATA" "$PGSOCKET_DIR" "$PGLOG_DIR"' in init_body
    assert "umask 077" in start_body
    assert 'url_file="$ROOT_DIR/.pgdata/qhh-smoke.database-url"' in start_body
    assert 'tmp_url_file="$(mktemp "$url_file.XXXXXX")"' in start_body
    assert 'database_url > "$tmp_url_file"' in start_body
    assert 'chmod 600 "$tmp_url_file"' in start_body
    assert 'mv -f "$tmp_url_file" "$url_file"' in start_body


def _qhh_run_guard_markers() -> dict[str, str]:
    """Anchor strings that must all precede the first chain/uv action per file
    (located by ``script.index`` so mutation-proof checks share one definition)."""
    return {
        "continuous_main": 'def main(argv: list[str] | None = None) -> int:',
        "continuous_guard": "def _require_detached_diagnostic_checkout",
        "continuous_guard_call": "_require_detached_diagnostic_checkout()",
        "continuous_db": "_require_slurm_reachable_database()",
        "continuous_run_root_mkdir": 'run_root.mkdir(parents=True, exist_ok=True)',
        "continuous_lock": "_exclusive_lock(",
        "continuous_subprocess": "subprocess.run(",
        "cycle_guard": 'BLOCKED: the QHH diagnostic chain cannot run from the canonical active checkout',
        "cycle_mkdir": 'mkdir -p "$RUN_ROOT" "$OBJECT_ROOT" "$CYCLE_ROOT"',
        "cycle_uv_first": "uv run ",
        "sbatch_guard": 'BLOCKED: the QHH diagnostic chain cannot run from the canonical active checkout',
        "sbatch_mkdir": "slurm-logs",
        "sbatch_exec": 'exec "$ROOT_DIR/scripts/run_qhh_cycle.sh"',
        "backend_guard": "BLOCKED: the QHH diagnostic chain cannot run from the canonical active checkout",
        "backend_mkdir": 'mkdir -p "$RUN_ROOT" "$OBJECT_ROOT"',
        "backend_uv_first": "uv run ",
    }


def test_qhh_python_main_guard_precedes_db_run_root_lock_and_subprocess() -> None:
    script = Path("scripts/run_qhh_continuous.py").read_text(encoding="utf-8")
    markers = _qhh_run_guard_markers()

    assert markers["continuous_guard"] in script
    assert markers["continuous_db"] in script
    assert markers["continuous_run_root_mkdir"] in script
    assert markers["continuous_lock"] in script
    assert markers["continuous_subprocess"] in script
    assert 'CANONICAL_ACTIVE_ROOT = Path("/scratch/frd_muziyao/NWM").resolve()' in script
    # The exact call must exist inside main() and be strictly ordered
    # def main < guard call < DB/run-root mkdir/lock/subprocess. The helper
    # definition alone ("def _require_detached_diagnostic_checkout") is not a
    # call and must not satisfy the seam.
    assert markers["continuous_guard_call"] in script
    main_index = script.index(markers["continuous_main"])
    guard_call_index = script.index(markers["continuous_guard_call"])
    assert main_index < guard_call_index
    assert guard_call_index < script.index(markers["continuous_db"])
    assert guard_call_index < script.index(markers["continuous_run_root_mkdir"])
    assert guard_call_index < script.index(markers["continuous_lock"])
    assert guard_call_index < script.index(markers["continuous_subprocess"])


def test_qhh_cycle_shell_guard_precedes_first_uv_run_and_mkdir() -> None:
    script = Path("scripts/run_qhh_cycle.sh").read_text(encoding="utf-8")
    markers = _qhh_run_guard_markers()

    # ROOT_DIR must be the canonical physical path (pwd -P); a logical symlink
    # alias of the active checkout must not slip past the guard.
    assert 'ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"' in script
    assert 'ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"' not in script
    assert 'if [[ "$ROOT_DIR" == "/scratch/frd_muziyao/NWM" ]]; then' in script
    assert markers["cycle_guard"] in script
    assert markers["cycle_mkdir"] in script
    assert markers["cycle_uv_first"] in script
    assert script.index('ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"') < script.index(
        markers["cycle_guard"]
    )
    assert script.index(markers["cycle_guard"]) < script.index(markers["cycle_mkdir"])
    assert script.index(markers["cycle_guard"]) < script.index(markers["cycle_uv_first"])


def _assert_backend_smoke_guard(text: str) -> None:
    """phase62: backend-smoke is the fourth detached-only boundary. Pure-text seam
    for in-memory mutations: the active-root rejection, the exact
    `.venv/bin/python` existence guard, and ``$PYTHON`` all precede any
    RUN_ROOT-derived state, mkdir, direct Python, or `uv run` action."""
    script = text
    markers = _qhh_run_guard_markers()

    assert 'ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"' in script
    assert 'ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"' not in script
    assert 'if [[ "$ROOT_DIR" == "/scratch/frd_muziyao/NWM" ]]; then' in script
    assert markers["backend_guard"] in script
    assert 'PYTHON="$ROOT_DIR/.venv/bin/python"' in script
    assert 'if [[ ! -x "$PYTHON" ]]; then' in script
    assert markers["backend_mkdir"] in script
    assert markers["backend_uv_first"] in script

    root_index = script.index('ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"')
    guard_index = script.index(markers["backend_guard"])
    python_def_index = script.index('PYTHON="$ROOT_DIR/.venv/bin/python"')
    exact_guard_index = script.index('if [[ ! -x "$PYTHON" ]]; then')
    mkdir_index = script.index(markers["backend_mkdir"])
    # First executable `uv run` line (prose/header mentions must not anchor).
    first_uv_index = min(
        script.index(line)
        for line in script.splitlines()
        if "uv run" in line and not line.lstrip().startswith("#") and not line.lstrip().startswith("printf ")
    )
    # Guard order before any side effect: active-root rejection, then the
    # exact-interpreter existence guard, then state/mkdir/Python/uv. The guarded
    # direct-Python DB check must also precede the migration scripts.
    assert root_index < guard_index
    assert guard_index < python_def_index
    assert python_def_index < exact_guard_index
    assert exact_guard_index < mkdir_index
    assert exact_guard_index < script.index('"$PYTHON" - "$path" "$status" "$reason"')
    assert exact_guard_index < first_uv_index
    assert script.index('"$PYTHON" - <<\'PY\'') < script.index("apply_smoke_migrations.py")


def test_qhh_backend_smoke_shell_guard_precedes_state_mkdir_direct_python_and_uv() -> None:
    script = Path("scripts/run_qhh_backend_smoke.sh").read_text(encoding="utf-8")
    _assert_backend_smoke_guard(script)


def _backend_shell_logical_lines(text: str) -> list[str]:
    """Bounded logical-shell view: join `\\` continuations, drop `#` comments and
    heredoc Python bodies (a `<<'PY'` opener swallows to the closing `PY`)."""
    physical = text.splitlines()
    logical: list[str] = []
    i = 0
    while i < len(physical):
        line = physical[i]
        if not line.strip() or line.lstrip().startswith("#"):
            i += 1
            continue
        if "<<" in line and line.rstrip().endswith("'PY'"):
            logical.append(line)
            i += 1
            while i < len(physical) and physical[i].rstrip() != "PY":
                i += 1
            i += 1  # the closing PY marker
            continue
        joined = line
        while joined.rstrip().endswith("\\") and i + 1 < len(physical):
            i += 1
            joined = joined[: joined.rstrip().rfind("\\")] + " " + physical[i].lstrip()
        logical.append(joined)
        i += 1
    return logical


def _backend_direct_python_calls(logical: list[str]) -> list[str]:
    """Direct-Python launcher lines (`if !`, `RUN_ID="$(...)`, or a leading
    `"$PYTHON"`/`python`/`python3`/`uv run python`)."""
    direct: list[str] = []
    for line in logical:
        stripped = line.lstrip()
        if stripped.startswith(("if ! ", 'RUN_ID="$(')) and "PYTHON" in line:
            direct.append(line)
            continue
        if stripped.startswith(("python ", "python3 ", "uv run python", '"$PYTHON" ')) and "PYTHON" in line:
            direct.append(line)
    return direct


def _assert_backend_inventory(text: str) -> None:
    """Lock direct-Python (10) and uv CLI (9) inventories: exact `"$PYTHON"`
    launchers/targets and exact `nhms-*`/dynamic forcing uv commands."""
    logical = _backend_shell_logical_lines(text)
    direct = _backend_direct_python_calls(logical)
    expected = [
        '"$PYTHON" - "$path" "$status" "$reason" <<',  # stdin: write_json_status
        'if ! "$PYTHON" - <<',  # stdin: DB gate
        '"$PYTHON" scripts/apply_smoke_migrations.py',
        '"$PYTHON" -m packages.common.migrate',
        '"$PYTHON" scripts/reset_qhh_smoke_db.py',
        '"$PYTHON" scripts/seed_qhh_forcing_stations.py',
        '"$PYTHON" scripts/seed_qhh_shud_output_segments.py',
        '"$PYTHON" scripts/create_qhh_shud_manifest.py',
        'RUN_ID="$("$PYTHON" - "$RUN_ROOT/create-qhh-shud-manifest.stdout.json"',  # stdin: RUN_ID parse
        '"$PYTHON" scripts/summarize_qhh_smoke_results.py',
    ]
    assert len(direct) == len(expected), f"expected {len(expected)} direct-Python calls, got {len(direct)}"
    for line in expected:
        # Each expected launcher must match exactly one collected call.
        matches = [ln for ln in direct if line.split(" ", 1)[1] in ln]
        assert len(matches) == 1, f"expected exactly one direct-Python call {line!r}"
        assert '"$PYTHON"' in matches[0] and "uv run" not in matches[0]

    stdin_calls = [ln for ln in direct if "<<'PY'" in ln]
    assert len(stdin_calls) == 3, f"expected 3 stdin direct-Python calls, got {len(stdin_calls)}"
    assert any('"$PYTHON" - "$path" "$status" "$reason" <<' in ln for ln in stdin_calls)
    assert any('if ! "$PYTHON" - <<' in ln for ln in stdin_calls)
    assert any('RUN_ID="$("$PYTHON" - "$RUN_ROOT/create-qhh-shud-manifest.stdout.json"' in ln for ln in stdin_calls)

    uv = [line for line in logical if line.lstrip().startswith("uv run ")]
    expected_uv = [
        "uv run nhms-model discover-basins",
        "uv run nhms-model publish-basins",
        "uv run nhms-model import-basins-registry",
        "uv run nhms-gfs download",
        "uv run nhms-canonical convert",
        'uv run "${FORCING_ARGS[@]}"',
        "uv run nhms-shud-runtime execute",
        "uv run nhms-parse shud-output",
        "uv run nhms-orchestrator publish-qdown",
    ]
    assert len(uv) == len(expected_uv), f"expected {len(expected_uv)} uv run CLIs, got {len(uv)}"
    for line in expected_uv:
        assert any(line in ln for ln in uv), f"missing uv CLI {line!r}"
    for line in uv:
        assert "uv run python" not in line, f"uv run python must not survive: {line!r}"
    assert (
        'FORCING_ARGS=(nhms-forcing produce --source-id gfs --cycle-time "$QHH_CYCLE_TIME" --model-id "$MODEL_ID")'
        in text
    )
    # The exact-interpreter existence guard must precede the first direct-Python call.
    assert 'if [[ ! -x "$PYTHON" ]]; then' in text
    assert text.index('if [[ ! -x "$PYTHON" ]]; then') < text.index(direct[0])


def test_qhh_backend_smoke_direct_python_uses_exact_detached_interpreter() -> None:
    script = Path("scripts/run_qhh_backend_smoke.sh").read_text(encoding="utf-8")
    _assert_backend_inventory(script)


def test_qhh_sbatch_canonicalization_and_guard_precede_mkdir_and_exec() -> None:
    script = Path("scripts/run_qhh_cycle.sbatch").read_text(encoding="utf-8")
    markers = _qhh_run_guard_markers()

    assert 'ROOT_DIR="$(pwd -P)"' in script
    assert 'ROOT_DIR="${QHH_REPO_ROOT:-/scratch/frd_muziyao/NWM}"' in script
    assert 'if [[ "$ROOT_DIR" == "/scratch/frd_muziyao/NWM" ]]; then' in script
    assert markers["sbatch_guard"] in script
    assert markers["sbatch_mkdir"] in script
    assert markers["sbatch_exec"] in script
    assert script.index('ROOT_DIR="$(pwd -P)"') < script.index(markers["sbatch_guard"])
    assert script.index(markers["sbatch_guard"]) < script.index(markers["sbatch_mkdir"])
    assert script.index(markers["sbatch_guard"]) < script.index(markers["sbatch_exec"])


def test_qhh_manifest_smoke_requires_detached_root_exact_interpreter_and_no_bare_uv() -> None:
    readme = Path("scripts/diagnostic/qhh/README.md").read_text(encoding="utf-8")

    assert "Run Boundary (authoritative)" in readme
    assert "/scratch/frd_muziyao/NWM" in readme
    assert "must **fail closed**" in readme
    assert "QHH_DIAGNOSTIC_CHECKOUT" in readme
    assert (
        '"$QHH_DIAGNOSTIC_CHECKOUT/.venv/bin/python" "$QHH_DIAGNOSTIC_CHECKOUT/scripts/'
        'run_qhh_continuous.py" --once --executor slurm'
    ) in readme
    assert "/scratch/frd_muziyao/NWM/.venv/bin/python -m pytest" in readme
    # The manifest must never show a bare uv launch of the QHH chain.
    assert "uv run python scripts/run_qhh_continuous.py" not in readme
    assert "uv run pytest" not in readme


def _assert_manifest_boundary(text: str) -> None:
    """The manifest's Run Boundary must enumerate all four entrypoints (scoped to
    that section so the tables below cannot mask a removal)."""
    readme = text

    boundary = readme[
        readme.index("Run Boundary (authoritative)") : readme.index("## Diagnostic Entrypoints")
    ]
    for token in (
        "scripts/run_qhh_continuous.py",
        "scripts/run_qhh_cycle.sh",
        "scripts/run_qhh_cycle.sbatch",
        "scripts/run_qhh_backend_smoke.sh",
    ):
        assert token in boundary
    assert "All four" in boundary


def test_qhh_manifest_authoritative_boundary_lists_four_entrypoints_including_backend_smoke() -> None:
    readme = Path("scripts/diagnostic/qhh/README.md").read_text(encoding="utf-8")
    _assert_manifest_boundary(readme)


def test_qhh_manifest_backend_smoke_entrypoint_semantics() -> None:
    """phase62: the manifest states backend-smoke's exact-interpreter and guard rule."""
    readme = Path("scripts/diagnostic/qhh/README.md").read_text(encoding="utf-8")

    assert "run_qhh_backend_smoke.sh" in readme
    assert "exact `.venv/bin/python`" in readme
    assert "detached + exact-interpreter guard" in readme


_BACKEND_SMOKE_LOCAL_LANE_HEADING = "## Backend Smoke On A Local Database"


def _assert_backend_smoke_local_lane_section(text: str) -> None:
    """The manifest's backend-smoke local-lane section must carry an explicitly
    detached recipe (no active-root $PWD recipe). Scoped to that section, and the
    ordering checks to its bash block, so the Run Boundary recipe and the prose
    above the block cannot satisfy them."""
    heading_line = f"\n{_BACKEND_SMOKE_LOCAL_LANE_HEADING}\n"
    padded = f"\n{text}"
    assert heading_line in padded, f"manifest has no {_BACKEND_SMOKE_LOCAL_LANE_HEADING!r} section"
    after_heading = padded[padded.index(heading_line) + len(heading_line) - 1 :]
    next_heading = after_heading.find("\n## ")
    section = after_heading if next_heading == -1 else after_heading[:next_heading]

    fence_open = "\n```bash\n"
    assert fence_open in section, "backend-smoke local-lane section has no ```bash block"
    block_body = section[section.index(fence_open) + len(fence_open) :]
    fence_close = block_body.find("\n```")
    assert fence_close != -1, "backend-smoke local-lane ```bash block is not closed"
    block = "\n" + block_body[:fence_close] + "\n"

    assert "QHH_DIAGNOSTIC_CHECKOUT" in block
    assert "pwd -P" in block
    assert "QHH_DIAGNOSTIC_CHECKOUT must be a detached worktree, not the active root" in block
    assert "$QHH_DIAGNOSTIC_CHECKOUT/.venv/bin/python" in block
    # A whole line: the guard's `$(cd "$QHH_DIAGNOSTIC_CHECKOUT" && pwd -P)` subshell
    # must not stand in for the directory change.
    cd_line = '\ncd "$QHH_DIAGNOSTIC_CHECKOUT"\n'
    assert cd_line in block

    cd_index = block.index(cd_line)
    assert block.index("scripts/local_pg.sh start") > cd_index
    assert block.index("scripts/run_qhh_backend_smoke.sh") > cd_index
    assert "uv run" not in block

    # The production postmaster listens on 55432 on node-27: no command of the
    # recipe may name that port (comments may warn against it).
    block_lines = block.splitlines()
    commands = [line.split(" #", 1)[0] for line in block_lines if not line.lstrip().startswith("#")]
    assert not [line for line in commands if "55432" in line], "recipe commands name the production port 55432"
    pgport_lines = [line for line in block_lines if line.startswith("export PGPORT=")]
    assert pgport_lines, "recipe does not export PGPORT"
    assert block.index("\n" + pgport_lines[0]) < block.index("scripts/local_pg.sh start"), (
        "export PGPORT= must come before scripts/local_pg.sh start"
    )

    # The smoke script must be reachable only when the local database started.
    start_and = "./scripts/local_pg.sh start &&\n"
    assert start_and in block, "smoke script is not chained after `./scripts/local_pg.sh start &&`"
    assert block.index("scripts/run_qhh_backend_smoke.sh") > block.index(start_and), (
        "smoke script must come after `./scripts/local_pg.sh start &&`"
    )
    assert not [
        line
        for line in block_lines
        if line.startswith(("./scripts/run_qhh_backend_smoke.sh", "export DATABASE_URL="))
    ], "a standalone smoke-script or DATABASE_URL line runs even when the start failed"
    start_at = block_lines.index(start_and.rstrip("\n"))
    script_at = next(
        number
        for number, line in enumerate(block_lines)
        if number > start_at and "scripts/run_qhh_backend_smoke.sh" in line
    )
    assert all(line.endswith(" \\") for line in block_lines[start_at + 1 : script_at]), (
        "lines between `start &&` and the smoke script must form one continued command (each ends with ` \\`)"
    )

    assert "$PWD/SHUD/shud" not in section
    assert "SHUD_EXECUTABLE=$QHH_DIAGNOSTIC_CHECKOUT/SHUD/shud" in section


def test_qhh_manifest_backend_smoke_local_lane_recipe_is_detached_explicit() -> None:
    readme = Path("scripts/diagnostic/qhh/README.md").read_text(encoding="utf-8")
    _assert_backend_smoke_local_lane_section(readme)


def test_qhh_continuous_module_smoke_requires_detached_root_exact_interpreter() -> None:
    module = Path("scripts/run_qhh_continuous.py").read_text(encoding="utf-8")

    assert "QHH_DIAGNOSTIC_CHECKOUT" in module
    assert '"$QHH_DIAGNOSTIC_CHECKOUT/.venv/bin/python"' in module
    assert "uv run python scripts/run_qhh_continuous.py" not in module


def test_qhh_cycle_header_requires_detached_root_and_forbids_bare_uv_smoke() -> None:
    script = Path("scripts/run_qhh_cycle.sh").read_text(encoding="utf-8")

    assert "QHH_DIAGNOSTIC_CHECKOUT" in script
    assert 'uv run python scripts/run_qhh_continuous.py --once --executor slurm' not in script


def test_qhh_cycle_shell_root_is_physical_canonical_through_symlink_alias(tmp_path: Path) -> None:
    """The cycle shell's ROOT_DIR must be the physical path, not a symlink alias."""
    real_root = tmp_path / "real-checkout"
    scripts_dir = real_root / "scripts"
    scripts_dir.mkdir(parents=True)
    probe = scripts_dir / "probe-root.sh"
    probe.write_text(
        'ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"; printf "%s" "$ROOT_DIR"\n',
        encoding="utf-8",
    )
    alias = tmp_path / "alias-checkout"
    alias.symlink_to(real_root)

    completed = subprocess.run(
        ["bash", str(alias / "scripts" / "probe-root.sh")],
        check=False,
        capture_output=True,
        text=True,
    )

    assert completed.returncode == 0, completed.stderr
    assert os.path.realpath(completed.stdout.strip()) == str(real_root.resolve())
    assert str(alias) not in completed.stdout


def _backend_smoke_mutants() -> dict[str, str]:
    """One representative regression per seam, each must turn the guard tests red.
    In-memory only — the parent tree is never modified."""
    script = Path("scripts/run_qhh_backend_smoke.sh").read_text(encoding="utf-8")
    guard_line = 'if [[ "$ROOT_DIR" == "/scratch/frd_muziyao/NWM" ]]; then'
    exact_line = 'if [[ ! -x "$PYTHON" ]]; then'
    direct_line = '"$PYTHON" - "$path" "$status" "$reason" <<\'PY\''
    migrate_line = '"$PYTHON" scripts/apply_smoke_migrations.py | tee "$RUN_ROOT/migrate.log"'
    gate_line = '"$PYTHON" - <<\'PY\''
    root_p = 'ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"'
    root = 'ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"'
    discover_needle = "uv run nhms-model discover-basins \\\n  --basins-root"
    guard_head, _guard_sep, guard_tail = script.partition(discover_needle)
    return {
        "guard_moved_after_uv": guard_head.replace(guard_line, "# guard removed").replace(
            'cannot run from the canonical active checkout (%s).\\n\' "$ROOT_DIR" >&2',
            "(no active-root rejection message)\\n' >&2",
        )
        + f"\n{guard_line}\n"
        + discover_needle
        + guard_tail,
        "root_not_physical_and_guard_removed": script.replace(root_p, root).replace(guard_line, "# guard removed"),
        "wrong_active_literal": script.replace(
            guard_line, 'if [[ "$ROOT_DIR" == "/wrong/active/root" ]]; then'
        ).replace(
            'no exact .venv/bin/python interpreter (%s).\\n\' "$PYTHON" >&2',
            "(no exact interpreter message)\\n' >&2",
        ).replace(
            'if [[ "$ROOT_DIR" == "/wrong/active/root" ]]; then',
            'if [[ "$ROOT_DIR" == "/wrong/active/root" || "$ROOT_DIR" == "/scratch/frd_muziyao/NWM" ]]; then',
        ).replace(root_p, root),
        "exact_interpreter_guard_removed": script.replace(exact_line, "# exact-interpreter guard removed").replace(
            'no exact .venv/bin/python interpreter (%s).\\n\' "$PYTHON" >&2',
            "(no exact interpreter message)\\n' >&2",
        ).replace(
            "# exact-interpreter guard removed",
            'if [[ ! -e "$ROOT_DIR/.venv/bin/python" ]]; then\n  :  # non-fatal reachability check\nfi',
        ),
        "reverted_one_direct_python": script.replace(
            direct_line, 'uv run python - "$path" "$status" "$reason" <<\'PY\''
        ),
        "reverted_migrate_script": script.replace(
            migrate_line, 'uv run python scripts/apply_smoke_migrations.py | tee "$RUN_ROOT/migrate.log"'
        ).replace(gate_line, 'uv run python - <<\'PY\''),
        # Remove backend-smoke from the Run Boundary region only (the entrypoint
        # table, helper-dependency rows, and rg guard below still name it).
        "removed_backend_from_manifest_boundary": (
            lambda readme: readme[: readme.index("Run Boundary (authoritative)")]
            + readme[readme.index("Run Boundary (authoritative)") : readme.index("## Diagnostic Entrypoints")]
            .replace(
                "`scripts/run_qhh_cycle.sbatch`, `scripts/run_qhh_backend_smoke.sh`) refuse to start",
                "`scripts/run_qhh_cycle.sbatch`) refuse to start",
            )
            .replace("(`run_qhh_backend_smoke.sh`) runs", "runs")
            + readme[readme.index("## Diagnostic Entrypoints") :]
        )(Path("scripts/diagnostic/qhh/README.md").read_text(encoding="utf-8")),
    }


@pytest.mark.parametrize(
    "mutation",
    [
        "guard_moved_after_uv",
        "root_not_physical_and_guard_removed",
        "wrong_active_literal",
        "exact_interpreter_guard_removed",
        "reverted_one_direct_python",
        "reverted_migrate_script",
        "removed_backend_from_manifest_boundary",
    ],
)
def test_qhh_backend_smoke_guard_mutations_are_red(mutation: str) -> None:
    """In-memory regressions must fail the phase62 static seam (red proof)."""
    source = _backend_smoke_mutants()[mutation]

    if mutation == "removed_backend_from_manifest_boundary":
        with pytest.raises(AssertionError):
            _assert_manifest_boundary(source)
        return

    raised = False
    try:
        _assert_backend_smoke_guard(source)
    except (AssertionError, ValueError):
        raised = True
    assert raised, "guard seam must reject the mutated script"
    # The active-root guard mutations must also fail the dedicated active-root
    # fail-closed seam (the exact-interpreter seam is covered by its own test).
    if mutation in {"guard_moved_after_uv", "root_not_physical_and_guard_removed", "wrong_active_literal"}:
        with pytest.raises(AssertionError):
            _assert_backend_smoke_active_root_rejection(source)
    else:
        with pytest.raises(AssertionError):
            _assert_backend_inventory(source)


def _assert_backend_smoke_active_root_rejection(text: str) -> None:
    """Active-root literal, physical ROOT_DIR, and rejection message must stay
    intact (the seam the guard/root/wrong-literal mutations regress)."""
    script = text
    assert 'ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"' in script
    assert 'if [[ "$ROOT_DIR" == "/scratch/frd_muziyao/NWM" ]]; then' in script
    assert "BLOCKED: the QHH diagnostic chain cannot run from the canonical active checkout" in script
    assert "scripts/diagnostic/qhh/README.md" in script
    assert script.index('ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"') < script.index(
        'if [[ "$ROOT_DIR" == "/scratch/frd_muziyao/NWM" ]]; then'
    )


def _backend_inventory_mutants() -> dict[str, str]:
    """In-memory regressions against the locked inventory (parent untouched);
    each targets a non-guard call (the summarize seed), unmaskable by the
    guard-ordering seam."""
    script = Path("scripts/run_qhh_backend_smoke.sh").read_text(encoding="utf-8")
    summarize = '"$PYTHON" scripts/summarize_qhh_smoke_results.py'
    publish_uv = "uv run nhms-orchestrator publish-qdown"
    return {
        "summarize_bare_python": script.replace(
            summarize, 'python scripts/summarize_qhh_smoke_results.py'
        ),
        "summarize_python3": script.replace(
            summarize, 'python3 scripts/summarize_qhh_smoke_results.py'
        ),
        "summarize_wrong_root": script.replace(
            summarize, '"$ROOT_DIR/venv/bin/python" scripts/summarize_qhh_smoke_results.py'
        ),
        "summarize_deleted": script.replace(summarize, ""),
        "publish_uv_bash": script.replace(publish_uv, "uv run bash publish-qdown"),
        "extra_unknown_uv": script.replace(publish_uv, "uv run nhms-orchestrator publish-qdown\nuv run nhms-mystery x"),
    }


@pytest.mark.parametrize(
    "mutation",
    [
        "summarize_bare_python",
        "summarize_python3",
        "summarize_wrong_root",
        "summarize_deleted",
        "publish_uv_bash",
        "extra_unknown_uv",
    ],
)
def test_qhh_backend_smoke_inventory_mutations_are_red(mutation: str) -> None:
    """In-memory inventory regressions must fail the locked-inventory seam."""
    source = _backend_inventory_mutants()[mutation]
    with pytest.raises(AssertionError):
        _assert_backend_inventory(source)


def test_qhh_backend_smoke_inventory_mutants_cover_each_mutation() -> None:
    """The inventory battery is non-degenerate: every mutant differs from the source."""
    script = Path("scripts/run_qhh_backend_smoke.sh").read_text(encoding="utf-8")
    mutants = _backend_inventory_mutants()
    for name, mutated in mutants.items():
        assert mutated != script, f"inventory mutant {name} must differ from the source"


def test_qhh_backend_smoke_active_root_rejection_is_fail_closed() -> None:
    script = Path("scripts/run_qhh_backend_smoke.sh").read_text(encoding="utf-8")
    _assert_backend_smoke_active_root_rejection(script)


def _assert_backend_smoke_exact_interpreter_guard(text: str) -> None:
    """Exact-interpreter existence guard stays fail-closed before the first
    `$PYTHON` invocation."""
    script = text
    assert 'if [[ ! -x "$PYTHON" ]]; then' in script
    assert 'exit 2' in script[script.index('if [[ ! -x "$PYTHON" ]]; then') :]
    assert "no exact .venv/bin/python interpreter" in script
    assert script.index('if [[ ! -x "$PYTHON" ]]; then') < script.index('"$PYTHON" - "$path" "$status" "$reason"')


def test_qhh_backend_smoke_exact_interpreter_guard_is_fail_closed() -> None:
    script = Path("scripts/run_qhh_backend_smoke.sh").read_text(encoding="utf-8")
    _assert_backend_smoke_exact_interpreter_guard(script)


def test_qhh_backend_smoke_mutants_cover_each_mutation() -> None:
    """The mutation battery is non-degenerate: every mutant differs from the source."""
    script = Path("scripts/run_qhh_backend_smoke.sh").read_text(encoding="utf-8")
    mutants = _backend_smoke_mutants()

    assert mutants["guard_moved_after_uv"] != script
    assert mutants["root_not_physical_and_guard_removed"] != script
    assert mutants["wrong_active_literal"] != script
    assert mutants["exact_interpreter_guard_removed"] != script
    assert mutants["reverted_one_direct_python"] != script
    assert mutants["reverted_migrate_script"] != script
    assert mutants["removed_backend_from_manifest_boundary"] != Path(
        "scripts/diagnostic/qhh/README.md"
    ).read_text(encoding="utf-8")


def test_qhh_backend_smoke_tests_never_write_tracked_sources() -> None:
    """The static tests must never write tracked repo sources (mutation proof is
    in-memory; write_text is only for tmp_path fixtures)."""
    test_src = Path(__file__).read_text(encoding="utf-8")
    for tracked in ("scripts/run_qhh_backend_smoke.sh", "scripts/diagnostic/qhh/README.md"):
        assert f'write_text({tracked!r}' not in test_src
    # A write back would name the tracked basename or restore a mutated copy;
    # check call-shaped occurrences excluding this self-check's own needles.
    needle = "original_scr" + "ipt"
    assert f"write_text({needle}" not in test_src
    needle_manifest = "original_man" + "ifest"
    assert f"write_text({needle_manifest}" not in test_src


class _QhhCatalogCursor:
    """DB-API boundary capture: catalog and run rows, never mocked script helpers."""

    def __init__(self, run_ids, *, forcing_ids=()):
        self.run_ids = tuple(run_ids)
        self.forcing_ids = tuple(forcing_ids)
        self.statements = []
        self.rows = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def cursor(self, **kwargs):
        return self

    def execute(self, sql, params=()):
        self.statements.append((sql, params))
        self.rows = []
        if "SELECT run_id FROM hydro.hydro_run" in sql:
            self.rows = [{"run_id": run} for run in self.run_ids]
        elif "SELECT run_id, status" in sql:
            self.rows = [{"run_id": params[0], "status": "succeeded"}]
        elif "SELECT forcing_version_id" in sql:
            self.rows = [{"forcing_version_id": forcing_id} for forcing_id in self.forcing_ids]
        elif "count(DISTINCT river_segment_key)" in sql:
            self.rows = [{"rows": 4, "segment_count": 2, "min_m3s": 1, "max_m3s": 3, "avg_m3s": 2}]

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


def test_qhh_reset_deletes_river_rows_from_the_one_fact_table(monkeypatch, tmp_path, capsys):
    """One river DELETE, located by run_key, against one table.

    This was `test_qhh_reset_routes_catalog_runs`, parametrized over a catalog
    probe (`information_schema` -> does `hydro_run.timeseries_store` exist?) and
    a per-run store that picked `hydro.river_timeseries` or
    `hydro.river_timeseries_legacy`. #1342's contract (task 6.3) deleted the
    column, the probe and the second table, so the routing cases have no
    subject; what remains -- and is what a smoke reset can actually get wrong --
    is the predicate and the fact that exactly one river DELETE is issued.
    """
    from scripts import reset_qhh_smoke_db as reset

    cursor = _QhhCatalogCursor(("old", "new"))
    monkeypatch.setenv("DATABASE_URL", "secret-do-not-print")
    monkeypatch.setattr(reset.psycopg2, "connect", lambda _: cursor)
    monkeypatch.setattr(reset, "RUN_ROOT", tmp_path)
    assert reset.main() == 0
    river_deletes = [
        (sql, params) for sql, params in cursor.statements
        if sql.startswith("DELETE FROM hydro.river_timeseries")
    ]
    assert len(river_deletes) == 1
    sql, params = river_deletes[0]
    assert sql == (
        "DELETE FROM hydro.river_timeseries WHERE "
        "run_key IN (SELECT run_key FROM hydro.hydro_run WHERE run_id = ANY(%s))"
    )
    assert params[0] == ["old", "new"]
    # Non-vacuity for the collapse: the dropped table must not be named at all.
    assert not any("river_timeseries_legacy" in sql for sql, _ in cursor.statements)
    assert not any("timeseries_store" in sql for sql, _ in cursor.statements)

    assert "secret-do-not-print" not in capsys.readouterr().out


def test_qhh_reset_deletes_forcing_rows_from_the_one_fact_table(monkeypatch, tmp_path):
    """One forcing DELETE, against the narrow table, and no catalog probe.

    This was parametrized over whether ``to_regclass`` found the renamed legacy
    table (fixture ``I14-1993.md`` D5): the reset issued a second, bare DELETE
    against it while it existed. Migration 000066 (task 8.2, fixture
    ``I14-1993-task82.md`` D3) drops that table, so the probe and the second
    statement have no subject; what remains is the one narrow DELETE, issued
    before the version rows go, selecting by key and never by a routing column.

    #1990 M1b: EQUALITY on the whole DELETE, not a prefix match.
    """
    from scripts import reset_qhh_smoke_db as reset

    cursor = _QhhCatalogCursor(("run",), forcing_ids=("forc_a", "forc_b"))
    monkeypatch.setenv("DATABASE_URL", "secret-do-not-print")
    monkeypatch.setattr(reset.psycopg2, "connect", lambda _: cursor)
    monkeypatch.setattr(reset, "RUN_ROOT", tmp_path)
    assert reset.main() == 0

    statements = [sql for sql, _ in cursor.statements]
    forcing_deletes = [
        (sql, params)
        for sql, params in cursor.statements
        if sql.startswith("DELETE FROM met.forcing_station_timeseries")
    ]
    narrow_delete = (
        f"DELETE FROM {FORCING_TABLE} AS fst WHERE fst.forcing_version_key IN ("
        "SELECT forcing_version_key FROM met.forcing_version WHERE forcing_version_id = ANY(%s))"
    )
    assert forcing_deletes == [(narrow_delete, (["forc_a", "forc_b"],))]
    # Non-vacuity for the collapse: no probe, and the dropped table is not named
    # in any statement or parameter.
    assert not any("to_regclass(" in sql for sql in statements)
    assert not any("_legacy" in sql or "_legacy" in repr(params) for sql, params in cursor.statements)
    version_delete = next(
        index for index, sql in enumerate(statements) if sql.startswith("DELETE FROM met.forcing_version WHERE")
    )
    assert all(statements.index(sql) < version_delete for sql, _ in forcing_deletes)
    assert not any("timeseries_store" in sql for sql in statements)


def test_qhh_summary_reads_the_one_fact_table_by_run_key(monkeypatch, tmp_path, capsys):
    """Was `test_qhh_summary_routes_catalog_run`; same collapse as the reset."""
    from scripts import summarize_qhh_smoke_results as summary

    cursor = _QhhCatalogCursor(("run",))
    monkeypatch.setenv("DATABASE_URL", "secret-do-not-print")
    monkeypatch.setenv("QHH_RUN_ID", "run")
    monkeypatch.setattr(summary.psycopg2, "connect", lambda _: cursor)
    monkeypatch.setattr(summary, "RUN_ROOT", tmp_path)
    assert summary.main() == 0
    reads = [(sql, params) for sql, params in cursor.statements if "FROM hydro.river_timeseries" in sql]
    assert len(reads) == 1
    sql, params = reads[0]
    assert "FROM hydro.river_timeseries\n" in sql
    assert params == ("run",)
    assert "WHERE run_key = (SELECT run_key FROM hydro.hydro_run WHERE run_id = %s)" in sql
    assert "variable" not in sql
    assert "count(DISTINCT river_segment_key)" in sql
    assert not any("river_timeseries_legacy" in sql for sql, _ in cursor.statements)
    assert not any("timeseries_store" in sql for sql, _ in cursor.statements)
    payload = json.loads((tmp_path / "qhh-result-summary.json").read_text())
    assert payload["river_timeseries"] == {
        "rows": 4, "segment_count": 2, "min_m3s": 1, "max_m3s": 3, "avg_m3s": 2,
    }
    assert "secret-do-not-print" not in capsys.readouterr().out
