from __future__ import annotations

from pathlib import Path

import pytest

from packages.common.state_qc import (
    MAX_STATE_IC_BYTES,
    cfg_ic_header_minute_index,
    cfg_ic_header_minute_time,
    cfg_ic_header_shape,
    normalize_state_negative_residuals,
    run_state_variable_qc,
    state_ic_structure_complete,
)


def _write_ic(
    path: Path,
    *,
    mesh: int,
    river: int,
    lake: int = 0,
    mesh_rows: list[list[float]] | None = None,
    river_rows: list[list[float]] | None = None,
    lake_rows: list[list[float]] | None = None,
    minute_time: float = 27000000.0,
) -> Path:
    header_counts = [str(mesh), str(river)]
    if lake:
        header_counts.append(str(lake))
    header = "\t".join([*header_counts, f"{minute_time:.6f}"])
    lines = [header]

    def _rows(count: int, supplied: list[list[float]] | None, cols: int) -> list[list[float]]:
        if supplied is not None:
            return supplied
        return [[float(i + 1), *([0.1] * cols)] for i in range(count)]

    for row in _rows(mesh, mesh_rows, 5):
        lines.append("\t".join(f"{value:.6f}" for value in row))
    for row in _rows(river, river_rows, 1):
        lines.append("\t".join(f"{value:.6f}" for value in row))
    if lake:
        for row in _rows(lake, lake_rows, 1):
            lines.append("\t".join(f"{value:.6f}" for value in row))

    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_happy_path_valid_ic_passes(tmp_path: Path) -> None:
    ic = _write_ic(tmp_path / "good.cfg.ic", mesh=3, river=2)
    result = run_state_variable_qc(ic, expected_mesh_count=3, expected_river_count=2)
    assert result.passed is True
    assert result.reason is None
    assert result.checks["row_counts"]["mesh"] == 3
    assert result.checks["row_counts"]["river"] == 2


def test_happy_path_with_lake_passes(tmp_path: Path) -> None:
    ic = _write_ic(tmp_path / "lake.cfg.ic", mesh=2, river=1, lake=1)
    result = run_state_variable_qc(
        ic, expected_mesh_count=2, expected_river_count=1, expected_lake_count=1
    )
    assert result.passed is True
    assert result.checks["row_counts"]["lake"] == 1


def test_row_count_mismatch_fails(tmp_path: Path) -> None:
    ic = _write_ic(tmp_path / "wrongcount.cfg.ic", mesh=3, river=2)
    result = run_state_variable_qc(ic, expected_mesh_count=5, expected_river_count=2)
    assert result.passed is False
    assert "mesh row count" in (result.reason or "")


def test_negative_state_value_fails(tmp_path: Path) -> None:
    ic = _write_ic(
        tmp_path / "neg.cfg.ic",
        mesh=2,
        river=1,
        mesh_rows=[[1.0, 0.1, 0.1, 0.1, 0.1, 0.1], [2.0, 0.1, -0.5, 0.1, 0.1, 0.1]],
    )
    result = run_state_variable_qc(ic, expected_mesh_count=2, expected_river_count=1)
    assert result.passed is False
    assert "negative" in (result.reason or "")


def test_native_shud_update_header_and_negative_zero_pass(tmp_path: Path) -> None:
    path = tmp_path / "native.cfg.ic.update"
    path.write_text(
        "2\t6\t27000000.000000\n"
        "Index\tCanopy\tSnow\tSurface\tUnsat\tGW\n"
        "1\t0.000000\t0.000000\t-0.000001\t0.000000\t0.000000\n"
        "2\t0.000000\t0.000000\t0.000000\t0.000000\t-0.000001\n"
        "Index\tRiver_Stage\n"
        "1\t0.000000\n",
        encoding="utf-8",
    )

    result = run_state_variable_qc(path, expected_mesh_count=2, expected_river_count=1)

    assert result.passed is True
    assert result.reason is None


def test_truncated_sectioned_native_update_fails_even_at_row_boundary(tmp_path: Path) -> None:
    path = tmp_path / "native-partial.cfg.ic.update"
    path.write_text(
        "3\t6\t27000000.000000\n"
        "Index\tCanopy\tSnow\tSurface\tUnsat\tGW\n"
        "1\t0.0\t0.0\t0.0\t0.0\t0.0\n"
        "2\t0.0\t0.0\t0.0\t0.0\t0.0\n",
        encoding="utf-8",
    )

    result = run_state_variable_qc(path)

    assert result.passed is False
    assert "truncated sectioned IC body" in (result.reason or "")


def test_native_shud_update_requires_all_expected_river_rows(tmp_path: Path) -> None:
    path = tmp_path / "native-river-partial.cfg.ic.update"
    path.write_text(
        "2\t6\t720.000000\n"
        "Index\tCanopy\tSnow\tSurface\tUnsat\tGW\n"
        "1\t0.0\t0.0\t0.0\t0.0\t0.0\n"
        "2\t0.0\t0.0\t0.0\t0.0\t0.0\n"
        "Index\tStage\n"
        "1\t0.1\n",
        encoding="utf-8",
    )

    assert state_ic_structure_complete(path, expected_mesh_count=2, expected_river_count=3) is False

    path.write_text(path.read_text(encoding="utf-8") + "2\t0.2\n3\t0.3\n", encoding="utf-8")

    result = run_state_variable_qc(path, expected_mesh_count=2, expected_river_count=3)
    assert result.passed is True
    assert result.checks["row_counts"]["river"] == 3
    assert state_ic_structure_complete(path, expected_mesh_count=2, expected_river_count=3) is True


def test_native_shud_lake_preamble_is_not_counted_as_a_river_row(tmp_path: Path) -> None:
    """QHH emits ``<lake-count> <columns>`` before the lake section header."""

    path = tmp_path / "native-lake.cfg.ic.update"
    path.write_text(
        "2\t6\t720.000000\n"
        "Index\tCanopy\tSnow\tSurface\tUnsat\tGW\n"
        "1\t0.0\t0.0\t0.0\t0.0\t0.0\n"
        "2\t0.0\t0.0\t0.0\t0.0\t0.0\n"
        "Index\tRiver_Stage\n"
        "1\t0.1\n"
        "2\t0.2\n"
        "1\t2\n"
        "Index\tLakeStage\n"
        "1\t0.3\n",
        encoding="utf-8",
    )

    result = run_state_variable_qc(
        path,
        expected_mesh_count=2,
        expected_river_count=2,
        expected_lake_count=1,
    )

    assert result.passed is True
    assert result.checks["row_counts"]["river"] == 2
    assert result.checks["row_counts"]["lake"] == 1
    assert state_ic_structure_complete(
        path,
        expected_mesh_count=2,
        expected_river_count=2,
        expected_lake_count=1,
    ) is True


def test_native_shud_lake_preamble_rejects_truncated_lake_body(tmp_path: Path) -> None:
    path = tmp_path / "native-lake-partial.cfg.ic.update"
    path.write_text(
        "1\t6\t720.000000\n"
        "Index\tCanopy\tSnow\tSurface\tUnsat\tGW\n"
        "1\t0.0\t0.0\t0.0\t0.0\t0.0\n"
        "Index\tRiver_Stage\n"
        "1\t0.1\n"
        "2\t2\n"
        "Index\tLakeStage\n"
        "1\t0.3\n",
        encoding="utf-8",
    )

    assert state_ic_structure_complete(path, expected_river_count=1) is False


def test_negative_beyond_roundoff_tolerance_fails(tmp_path: Path) -> None:
    ic = _write_ic(
        tmp_path / "neg_tolerance.cfg.ic",
        mesh=1,
        river=1,
        mesh_rows=[[1.0, 0.1, -0.02, 0.1, 0.1, 0.1]],
    )

    result = run_state_variable_qc(ic, expected_mesh_count=1, expected_river_count=1)

    assert result.passed is False
    assert "negative" in (result.reason or "")


def test_bounded_unsat_negative_is_projected_to_physical_zero(tmp_path: Path) -> None:
    rows = [[float(index + 1), 0.1, 0.1, 0.1, 0.1, 0.1] for index in range(100)]
    rows[73][4] = -0.014834
    ic = _write_ic(tmp_path / "bounded-unsat.cfg.ic", mesh=100, river=1, mesh_rows=rows)

    raw_result = run_state_variable_qc(ic, expected_mesh_count=100, expected_river_count=1)
    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))
    normalized = tmp_path / "normalized.cfg.ic"
    normalized.write_text(normalization.content, encoding="utf-8")

    assert raw_result.passed is False
    assert normalization.accepted is True
    assert normalization.normalized_unsat_row_count == 1
    assert normalization.max_unsat_correction_m == pytest.approx(0.014834)
    assert run_state_variable_qc(normalized, expected_mesh_count=100, expected_river_count=1).passed is True


def test_isolated_25mm_unsat_ode_overshoot_is_projected_to_dry_floor(tmp_path: Path) -> None:
    rows = [[float(index + 1), 0.1, 0.1, 0.1, 0.1, 0.1] for index in range(1000)]
    rows[73][4] = -0.025409
    ic = _write_ic(tmp_path / "isolated-unsat-overshoot.cfg.ic", mesh=1000, river=1, mesh_rows=rows)

    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))
    normalized = tmp_path / "isolated-unsat-overshoot-normalized.cfg.ic"
    normalized.write_text(normalization.content, encoding="utf-8")

    assert normalization.accepted is True
    assert normalization.max_unsat_correction_m == pytest.approx(0.025409)
    assert normalization.mean_unsat_correction_m == pytest.approx(0.000025409)
    assert run_state_variable_qc(normalized, expected_mesh_count=1000, expected_river_count=1).passed is True


def test_unsat_negative_beyond_the_old_repair_ceiling_is_now_clamped(tmp_path: Path) -> None:
    """The per-cell unsat ceiling is gone: 50 mm+ residuals clamp instead of failing.

    Inverted from ``test_unsat_negative_beyond_repair_ceiling_remains_qc_failure``
    by owner directive. The value is still counted at its true magnitude, so the
    domain-mean cap keeps its authority -- and here that cap is the binding
    constraint, not a formality: the unsat cap is 2.0e-4, so this same 50 mm
    residual on a 100-cell mesh (5.0e-4) is still REJECTED. 1000 cells is the
    smallest mesh on which a lone 50 mm unsat residual clears the cap.
    """

    rows = [[float(index + 1), 0.1, 0.1, 0.1, 0.1, 0.1] for index in range(1000)]
    rows[73][4] = -0.050001
    ic = _write_ic(tmp_path / "excess-unsat.cfg.ic", mesh=1000, river=1, mesh_rows=rows)

    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))
    normalized = tmp_path / "excess-normalized.cfg.ic"
    normalized.write_text(normalization.content, encoding="utf-8")

    assert normalization.accepted is True
    assert normalization.normalized_unsat_row_count == 1
    assert normalization.max_unsat_correction_m == pytest.approx(0.050001)
    assert normalization.over_tolerance_clamp_count == 1
    assert normalization.max_correction_m == pytest.approx(0.050001)
    assert run_state_variable_qc(normalized, expected_mesh_count=1000, expected_river_count=1).passed is True


def test_lone_fifty_millimetre_unsat_residual_still_fails_a_small_mesh(tmp_path: Path) -> None:
    """The unsat mean cap survives the ceiling removal and still fails closed.

    Same value as the test above on a 100-cell mesh: 0.050001 / 100 = 5.0e-4,
    above the 2.0e-4 unsat cap. Pins that removing the per-cell ceiling did NOT
    make the projection unconditional -- the mean caps are still real gates.
    """

    rows = [[float(index + 1), 0.1, 0.1, 0.1, 0.1, 0.1] for index in range(100)]
    rows[73][4] = -0.050001
    ic = _write_ic(tmp_path / "small-mesh-unsat.cfg.ic", mesh=100, river=1, mesh_rows=rows)

    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))

    assert normalization.accepted is False
    assert "unsat negative-residual domain-mean correction" in (normalization.reason or "")
    assert normalization.content == ic.read_text(encoding="utf-8")


def test_many_submillimetre_unsat_residuals_use_mean_severity_not_row_fraction(tmp_path: Path) -> None:
    rows = [[float(index + 1), 0.1, 0.1, 0.1, 0.1, 0.1] for index in range(100)]
    for index in range(7):
        rows[index][4] = -0.000379
    ic = _write_ic(tmp_path / "many-tiny-unsat.cfg.ic", mesh=100, river=1, mesh_rows=rows)

    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))

    assert normalization.accepted is True
    assert normalization.normalized_unsat_row_count == 7
    assert normalization.mean_unsat_correction_m == pytest.approx(0.00002653)


def test_large_domain_mean_unsat_projection_is_rejected(tmp_path: Path) -> None:
    rows = [[float(index + 1), 0.1, 0.1, 0.1, 0.1, 0.1] for index in range(100)]
    for index in range(100):
        rows[index][4] = -0.001
    ic = _write_ic(tmp_path / "widespread-unsat.cfg.ic", mesh=100, river=1, mesh_rows=rows)

    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))

    assert normalization.accepted is False
    assert normalization.normalized_unsat_row_count == 100
    assert "above" in (normalization.reason or "")


def test_out_of_range_value_fails(tmp_path: Path) -> None:
    ic = _write_ic(
        tmp_path / "huge.cfg.ic",
        mesh=1,
        river=1,
        mesh_rows=[[1.0, 0.1, 0.1, 1.0e9, 0.1, 0.1]],
    )
    result = run_state_variable_qc(ic, expected_mesh_count=1, expected_river_count=1)
    assert result.passed is False
    assert "exceeds bound" in (result.reason or "")


def test_non_finite_value_fails(tmp_path: Path) -> None:
    path = tmp_path / "nan.cfg.ic"
    path.write_text(
        "2\t1\t27000000.000000\n"
        "1\t0.1\t0.1\tnan\t0.1\t0.1\n"
        "2\t0.1\t0.1\t0.1\t0.1\t0.1\n"
        "1\t0.5\n",
        encoding="utf-8",
    )
    result = run_state_variable_qc(path, expected_mesh_count=2, expected_river_count=1)
    assert result.passed is False
    assert "not finite" in (result.reason or "")


def test_empty_file_is_parse_failure(tmp_path: Path) -> None:
    path = tmp_path / "empty.cfg.ic"
    path.write_text("", encoding="utf-8")
    result = run_state_variable_qc(path)
    assert result.passed is False
    assert "parse failed" in (result.reason or "").lower()


def test_truncated_body_is_parse_failure(tmp_path: Path) -> None:
    path = tmp_path / "trunc.cfg.ic"
    path.write_text("5\t3\t27000000.000000\n1\t0.1\t0.1\t0.1\t0.1\t0.1\n", encoding="utf-8")
    result = run_state_variable_qc(path)
    assert result.passed is False
    assert "parse failed" in (result.reason or "").lower()


def test_non_numeric_row_is_parse_failure(tmp_path: Path) -> None:
    path = tmp_path / "garbage.cfg.ic"
    path.write_text(
        "1\t1\t27000000.000000\nhello world here we go\n1\t0.5\n",
        encoding="utf-8",
    )
    result = run_state_variable_qc(path)
    assert result.passed is False
    assert "parse failed" in (result.reason or "").lower()


def test_missing_file_is_parse_failure(tmp_path: Path) -> None:
    result = run_state_variable_qc(tmp_path / "does_not_exist.cfg.ic")
    assert result.passed is False
    assert result.reason is not None


def test_water_balance_within_threshold_passes(tmp_path: Path) -> None:
    ic = _write_ic(tmp_path / "wb_ok.cfg.ic", mesh=2, river=1)
    result = run_state_variable_qc(
        ic,
        expected_mesh_count=2,
        expected_river_count=1,
        water_balance={
            "threshold": 0.05,
            "deltas": {"soil_moisture": 0.01, "groundwater": 0.0, "channel_storage": 0.02},
        },
    )
    assert result.passed is True
    assert result.checks["water_balance"]["passed"] is True


def test_water_balance_over_threshold_fails(tmp_path: Path) -> None:
    ic = _write_ic(tmp_path / "wb_bad.cfg.ic", mesh=2, river=1)
    result = run_state_variable_qc(
        ic,
        expected_mesh_count=2,
        expected_river_count=1,
        water_balance={"threshold": 0.05, "deltas": {"groundwater": 0.5}},
    )
    assert result.passed is False
    assert "water-balance" in (result.reason or "")


def test_water_balance_absent_is_skipped(tmp_path: Path) -> None:
    ic = _write_ic(tmp_path / "wb_skip.cfg.ic", mesh=1, river=1)
    result = run_state_variable_qc(ic, expected_mesh_count=1, expected_river_count=1)
    assert result.passed is True
    assert result.checks["water_balance"] == "skipped"


# ---------------------------------------------------------------------------
# Bounded read (OOM protection): oversized / binary input -> QC fail, never crash
# ---------------------------------------------------------------------------


def test_oversized_ic_fails_without_crash(tmp_path: Path) -> None:
    # A file larger than MAX_STATE_IC_BYTES must fail QC (parse failure), not be read
    # unboundedly into memory. Write a valid header then pad past the limit.
    path = tmp_path / "huge.cfg.ic"
    header = "2\t1\t27000000.000000\n"
    padding = "1\t0.1\n" * 8  # a few valid data rows
    body = header + padding
    # Pad with a long comment-free numeric line repeated to exceed the byte limit.
    filler = ("2 0.1\n") * ((MAX_STATE_IC_BYTES // 6) + 16)
    path.write_text(body + filler, encoding="utf-8")
    assert path.stat().st_size > MAX_STATE_IC_BYTES

    result = run_state_variable_qc(path)
    assert result.passed is False
    assert result.reason is not None
    assert "limit" in (result.reason or "").lower() or "exceeds" in (result.reason or "").lower()


def test_binary_non_utf8_ic_fails_without_crash(tmp_path: Path) -> None:
    # Non-UTF-8 / binary garbage must be a QC failure, not a UnicodeDecodeError crash.
    path = tmp_path / "binary.cfg.ic"
    path.write_bytes(b"\xff\xfe\x00\x01\x02 not valid utf-8 \x80\x81")

    result = run_state_variable_qc(path)
    assert result.passed is False
    assert result.reason is not None


# ---------------------------------------------------------------------------
# Missing state columns + header/body lake inconsistency -> QC fail
# ---------------------------------------------------------------------------


def test_missing_state_columns_row_fails(tmp_path: Path) -> None:
    # A river row with only the element id and no state column is structurally short:
    # missing state columns -> QC fail (not silently range-checked on absent columns).
    path = tmp_path / "shortrow.cfg.ic"
    ic = _write_ic(
        path,
        mesh=1,
        river=1,
        mesh_rows=[[1.0, 0.1, 0.1, 0.1, 0.1, 0.1]],
        river_rows=[[1.0]],  # id only, missing river_stage state column
    )
    result = run_state_variable_qc(ic, expected_mesh_count=1, expected_river_count=1)
    assert result.passed is False
    assert "missing state columns" in (result.reason or "")


def test_header_declares_lake_but_body_missing_lake_fails(tmp_path: Path) -> None:
    # Header reports lake_count=1 but the body has no lake row. Silently truncating to
    # an empty lake block masks a corrupt/truncated restart file -> must be QC fail.
    path = tmp_path / "lake_missing.cfg.ic"
    # mesh=1, river=1 rows present, but no lake row despite header lake=1.
    header = "1\t1\t1\t27000000.000000\n"
    body = "1\t0.1\t0.1\t0.1\t0.1\t0.1\n1\t0.1\n"  # mesh row + river row only
    path.write_text(header + body, encoding="utf-8")

    result = run_state_variable_qc(path, expected_mesh_count=1, expected_river_count=1, expected_lake_count=1)
    assert result.passed is False
    assert "lake" in (result.reason or "").lower()


def test_cfg_ic_header_minute_index_3_token_no_lake() -> None:
    # Native <mesh> <mesh-state-columns> <minute-time>: time is the trailing token.
    header = ["100", "50", "27000000.000000"]
    assert cfg_ic_header_minute_index(header) == 2
    assert cfg_ic_header_minute_time(header) == 27000000.0


def test_cfg_ic_header_minute_index_4_token_with_lake() -> None:
    # <mesh> <river> <lake> <minute-time>: minute-time is the LAST token (index 3),
    # NOT the lake count at index 2.
    header = ["100", "50", "3", "27000000.000000"]
    assert cfg_ic_header_minute_index(header) == 3
    assert cfg_ic_header_minute_time(header) == 27000000.0


def test_cfg_ic_header_minute_no_numeric_returns_none() -> None:
    assert cfg_ic_header_minute_index(["mesh", "river"]) is None
    assert cfg_ic_header_minute_time(["mesh", "river"]) is None
    # Single numeric token is insufficient (need a count + minute-time pair).
    assert cfg_ic_header_minute_index(["27000000.0"]) is None
    assert cfg_ic_header_minute_time([]) is None


# ---------------------------------------------------------------------------
# cfg_ic_header_shape (#1197): the single header content-shape rule shared by the
# registration, direct-grid provision and packaged-IC qualification gates.
# ---------------------------------------------------------------------------


def test_cfg_ic_header_shape_accepts_native_three_token_layout() -> None:
    shape = cfg_ic_header_shape(["23106", "6", "29714400.000000"])
    assert shape.valid is True
    assert shape.reason is None
    assert shape.numeric_token_count == 3
    assert shape.mesh_count == 23106


def test_cfg_ic_header_shape_accepts_compatibility_four_token_layout() -> None:
    shape = cfg_ic_header_shape(["100", "50", "3", "27000000.000000"])
    assert shape.valid is True
    assert shape.reason is None
    assert shape.numeric_token_count == 4
    assert shape.mesh_count == 100


def test_cfg_ic_header_shape_rejects_the_incident_two_token_header() -> None:
    # The exact lh_gl delivery from issue #1197. Two numeric tokens is precisely the
    # shape the runtime mis-reads as "<count> <minute-time>", overwriting the
    # mesh-state COLUMN COUNT with an epoch-minute.
    shape = cfg_ic_header_shape(["23106", "6"])
    assert shape.valid is False
    assert shape.numeric_token_count == 2
    assert shape.mesh_count == 23106
    # AC-3 locatability: the operator must be able to read the actual count off the
    # reason without re-opening the file.
    assert "2 numeric token(s)" in (shape.reason or "")


@pytest.mark.parametrize(
    ("tokens", "expected_count"),
    [
        ([], 0),
        (["mesh", "columns", "time"], 0),
        (["23106"], 1),
        (["1", "2", "3", "4", "5"], 5),
        (["1", "2", "3", "4", "5", "6"], 6),
    ],
)
def test_cfg_ic_header_shape_rejects_every_non_three_or_four_token_count(
    tokens: list[str], expected_count: int
) -> None:
    shape = cfg_ic_header_shape(tokens)
    assert shape.valid is False
    assert shape.numeric_token_count == expected_count
    assert f"{expected_count} numeric token(s)" in (shape.reason or "")


def test_cfg_ic_header_shape_counts_only_numeric_tokens_in_a_mixed_header() -> None:
    # Non-numeric tokens are not counted, and they do not shift the mesh count off
    # the FIRST numeric token.
    shape = cfg_ic_header_shape(["#", "23106", "columns", "6", "29714400.000000"])
    assert shape.numeric_token_count == 3
    assert shape.mesh_count == 23106
    assert shape.valid is True


def test_cfg_ic_header_shape_cross_checks_the_mesh_element_count() -> None:
    matched = cfg_ic_header_shape(["484", "6", "38920320.000000"], expected_mesh_count=484)
    assert matched.valid is True

    mismatched = cfg_ic_header_shape(["484", "6", "38920320.000000"], expected_mesh_count=6335)
    assert mismatched.valid is False
    assert mismatched.mesh_count == 484
    # The reason has to name BOTH counts for the operator to see which side is wrong.
    assert "484" in (mismatched.reason or "")
    assert "6335" in (mismatched.reason or "")


def test_cfg_ic_header_shape_skips_the_mesh_cross_check_when_no_count_is_supplied() -> None:
    # The packaged-IC qualification gates probe one object without its .sp.mesh, so
    # they pass no expected count and must not be blocked by its absence.
    shape = cfg_ic_header_shape(["484", "6", "38920320.000000"])
    assert shape.valid is True


def test_cfg_ic_header_shape_rejects_a_non_integer_mesh_token_against_an_expected_count() -> None:
    shape = cfg_ic_header_shape(["484.5", "6", "38920320.000000"], expected_mesh_count=484)
    assert shape.valid is False
    assert shape.mesh_count is None


def test_cfg_ic_header_shape_leaves_the_existing_minute_index_helpers_untouched() -> None:
    # The new helper is a bypass, not a replacement: the shift/read rule keeps its
    # historical "LAST numeric token" semantics for every existing caller, including
    # on the two-token header the new helper rejects.
    assert cfg_ic_header_minute_index(["23106", "6"]) == 1
    assert cfg_ic_header_minute_time(["23106", "6"]) == 6.0


def _write_native_ic(
    path: Path,
    *,
    mesh_rows: list[list[float]],
    river_rows: list[list[float]],
    lake_rows: list[list[float]] | None = None,
    minute_time: float = 27000000.0,
) -> Path:
    """Write a native sectioned SHUD ``.cfg.ic`` (the production layout).

    The header's second token is the mesh-state COLUMN count, not a river count.
    """

    lines = [f"{len(mesh_rows)}\t6\t{minute_time:.6f}", "Index\tCanopy\tSnow\tSurface\tUnsat\tGW"]
    lines.extend("\t".join(f"{value:.6f}" for value in row) for row in mesh_rows)
    lines.append("Index\tStage")
    lines.extend("\t".join(f"{value:.6f}" for value in row) for row in river_rows)
    if lake_rows:
        lines.append(f"{len(lake_rows)}\t2")
        lines.append("Index\tLakeStage")
        lines.extend("\t".join(f"{value:.6f}" for value in row) for row in lake_rows)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _flat_mesh_rows(count: int) -> list[list[float]]:
    return [[float(index + 1), 0.1, 0.1, 0.1, 0.1, 0.1] for index in range(count)]


def _flat_river_rows(count: int) -> list[list[float]]:
    return [[float(index + 1), 0.5] for index in range(count)]


def test_basins_dth_yj_onboarding_river_residuals_are_projected_to_the_dry_bed(
    tmp_path: Path,
) -> None:
    """The exact shape that stalled the #1699 backfill on the retired node-22 host.

    Five negative ``Stage`` values in an 8,622-reach basin, worst -0.105880 m.
    """

    mesh_rows = _flat_mesh_rows(9869)
    river_rows = _flat_river_rows(8622)
    for reach_index, value in (
        (1886, -0.087910),
        (1887, -0.102668),
        (2196, -0.014297),
        (5816, -0.027905),
        (7553, -0.105880),
    ):
        river_rows[reach_index][1] = value
    ic = _write_native_ic(tmp_path / "dth-yj.cfg.ic", mesh_rows=mesh_rows, river_rows=river_rows)

    raw_result = run_state_variable_qc(ic, expected_mesh_count=9869, expected_river_count=8622)
    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))
    normalized = tmp_path / "dth-yj-normalized.cfg.ic"
    normalized.write_text(normalization.content, encoding="utf-8")

    assert raw_result.passed is False
    assert "negative" in (raw_result.reason or "")

    assert normalization.accepted is True
    assert normalization.normalized_river_row_count == 5
    assert normalization.river_row_count == 8622
    assert normalization.max_river_correction_m == pytest.approx(0.105880)
    assert normalization.mean_river_correction_m == pytest.approx(0.338660 / 8622)
    assert normalization.normalized_unsat_row_count == 0

    evidence = normalization.evidence()
    assert evidence["policy"] == "unbounded_physical_zero_projection_v4"
    assert "max_river_negative_repair_m" not in evidence
    assert "max_unsat_negative_repair_m" not in evidence
    assert evidence["max_river_mean_correction_m"] == pytest.approx(2.0e-3)
    assert evidence["normalized_river_row_fraction"] == pytest.approx(5 / 8622)
    assert evidence["over_tolerance_clamp_count"] == 5
    assert evidence["max_correction_m"] == pytest.approx(0.105880)

    assert run_state_variable_qc(
        normalized, expected_mesh_count=9869, expected_river_count=8622
    ).passed is True


def test_single_tolerated_river_residual_passes_on_the_smallest_production_basin(
    tmp_path: Path,
) -> None:
    """Denominator pin: 319 reaches is the smallest production river count.

    With no per-cell ceiling the river mean cap is the sole rejection criterion,
    and its denominator is the river row count. Mirroring the unsat cap (2.0e-4)
    would fail this basin closed on a single decimetre residual. This test
    reddens if the river mean cap is ever tightened toward that value.
    """

    river_rows = _flat_river_rows(319)
    river_rows[100][1] = -0.105880
    ic = _write_native_ic(
        tmp_path / "small-basin.cfg.ic", mesh_rows=_flat_mesh_rows(50), river_rows=river_rows
    )

    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))

    assert normalization.accepted is True
    assert normalization.normalized_river_row_count == 1
    assert normalization.mean_river_correction_m == pytest.approx(0.105880 / 319)


def test_basins_dth_yj_ifs_lone_decimetre_residual_is_clamped(tmp_path: Path) -> None:
    """The exact shape that falsified the 0.2 m ceiling on the retired node-22 host (job 33072_4).

    One ``Stage`` of -0.216031 m in the same 8,622-reach basin under IFS forcing:
    the single largest negative river value anywhere in the 4,327-file published
    population. It is the pin for "no per-cell ceiling" -- reintroducing any
    ceiling below 0.216031 reddens this test.
    """

    river_rows = _flat_river_rows(8622)
    river_rows[1886][1] = -0.216031
    ic = _write_native_ic(
        tmp_path / "dth-yj-ifs.cfg.ic", mesh_rows=_flat_mesh_rows(9869), river_rows=river_rows
    )

    raw_result = run_state_variable_qc(ic, expected_mesh_count=9869, expected_river_count=8622)
    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))
    normalized = tmp_path / "dth-yj-ifs-normalized.cfg.ic"
    normalized.write_text(normalization.content, encoding="utf-8")

    assert raw_result.passed is False
    assert normalization.accepted is True
    assert normalization.normalized_river_row_count == 1
    assert normalization.max_river_correction_m == pytest.approx(0.216031)
    assert normalization.mean_river_correction_m == pytest.approx(0.216031 / 8622)
    assert normalization.over_tolerance_clamp_count == 1
    assert run_state_variable_qc(
        normalized, expected_mesh_count=9869, expected_river_count=8622
    ).passed is True


def test_basin_wide_river_collapse_breaches_the_domain_mean_cap(tmp_path: Path) -> None:
    """Every reach carrying a within-ceiling negative is a routing failure, not noise."""

    river_rows = _flat_river_rows(1000)
    for row in river_rows:
        row[1] = -0.05
    ic = _write_native_ic(
        tmp_path / "river-collapse.cfg.ic", mesh_rows=_flat_mesh_rows(50), river_rows=river_rows
    )

    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))

    assert normalization.accepted is False
    assert "river-stage negative-residual domain-mean correction" in (normalization.reason or "")
    assert normalization.mean_river_correction_m == pytest.approx(0.05)
    assert normalization.content == ic.read_text(encoding="utf-8")


def test_mesh_columns_outside_unsat_are_also_clamped(tmp_path: Path) -> None:
    """The clamp is universal: ``Surface`` is neither Unsat nor Stage and still clamps.

    Inverted from the old ``..._keep_the_ten_millimetre_tolerance_...`` test.
    Note the residual this pins: ``Surface`` has NO domain-mean cap, so a value
    here is bounded by nothing but the evidence log.
    """

    mesh_rows = _flat_mesh_rows(50)
    mesh_rows[7][3] = -0.105880
    ic = _write_native_ic(
        tmp_path / "mesh-surface-negative.cfg.ic",
        mesh_rows=mesh_rows,
        river_rows=_flat_river_rows(319),
    )

    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))
    normalized = tmp_path / "mesh-surface-negative-normalized.cfg.ic"
    normalized.write_text(normalization.content, encoding="utf-8")

    assert normalization.accepted is True
    assert normalization.normalized_value_count == 1
    assert normalization.normalized_unsat_row_count == 0
    assert normalization.normalized_river_row_count == 0
    assert normalization.over_tolerance_clamp_count == 1
    assert normalization.max_correction_m == pytest.approx(0.105880)
    assert run_state_variable_qc(
        normalized, expected_mesh_count=50, expected_river_count=319
    ).passed is True


def test_lake_stage_is_clamped_too_and_is_counted_against_no_cap(tmp_path: Path) -> None:
    """Lake was deliberately fail-closed; the universal clamp relaxes it.

    Inverted from ``test_lake_stage_is_not_relaxed_by_the_river_ceiling`` by owner
    directive. Recorded residual: lake has no residual evidence base AND no
    domain-mean cap, so a lake-wide collapse is now invisible to rejection.
    """

    ic = _write_native_ic(
        tmp_path / "lake-negative.cfg.ic",
        mesh_rows=_flat_mesh_rows(2),
        river_rows=_flat_river_rows(2),
        lake_rows=[[1.0, -0.05]],
    )

    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))
    normalized = tmp_path / "lake-negative-normalized.cfg.ic"
    normalized.write_text(normalization.content, encoding="utf-8")

    assert normalization.accepted is True
    assert normalization.normalized_value_count == 1
    assert normalization.normalized_river_row_count == 0
    assert normalization.over_tolerance_clamp_count == 1
    assert run_state_variable_qc(
        normalized, expected_mesh_count=2, expected_river_count=2, expected_lake_count=1
    ).passed is True


def test_compatibility_layout_river_rows_get_the_same_relaxation(tmp_path: Path) -> None:
    """Non-sectioned files derive river rows from the header, not section headers."""

    river_rows = _flat_river_rows(400)
    river_rows[3][1] = -0.09
    ic = _write_ic(
        tmp_path / "compat-river.cfg.ic",
        mesh=50,
        river=400,
        mesh_rows=_flat_mesh_rows(50),
        river_rows=river_rows,
    )

    normalization = normalize_state_negative_residuals(ic.read_text(encoding="utf-8"))
    normalized = tmp_path / "compat-river-normalized.cfg.ic"
    normalized.write_text(normalization.content, encoding="utf-8")

    assert normalization.accepted is True
    assert normalization.normalized_river_row_count == 1
    assert normalization.river_row_count == 400
    assert run_state_variable_qc(
        normalized, expected_mesh_count=50, expected_river_count=400
    ).passed is True
