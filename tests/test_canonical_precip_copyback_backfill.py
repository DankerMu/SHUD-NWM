"""Requirement-driven tests for ``scripts/canonical_precip_copyback_backfill.py`` (#2008).

Contract (canonical-precip-copyback spec, Requirement 2):

* mirrors every ``canonical/<storage_source>/<cycle_token>/prcp_rate_or_amount/``
  plus each source's ``canonical/<storage_source>/grid/*/`` under ``--source-root``
  into ``--copyback-root`` on the identical keyspace, copying the on-disk
  directory names verbatim (no source-id normalization -- the script must not
  import the publisher's ``normalize_source_id``);
* prints a JSON summary to stdout listing every cycle with copied/skipped/failed;
* writes by default, ``--dry-run`` creates no file and no directory;
* exit 0 with no failure, 1 when something failed, 2 for unusable roots;
* imports the standard library plus exactly one in-tree module,
  ``packages.common.copyback_guard`` (#2035), whose own import closure is
  standard library only, so the frozen checkout of the compute hosts can run it as
  ``<pinned python> -m scripts.canonical_precip_copyback_backfill`` without
  triggering an environment build;
* refuses a symlinked *tree root* (``canonical/``, ``canonical/<S>/grid/``,
  ``canonical/<S>/<cycle>/prcp_rate_or_amount/``) instead of deep-copying
  whatever lives outside ``--source-root``. That is one of three distinct rules:
  entries *inside* a tree are refused per entry, while the directory names the
  script *discovers* by listing (``<S>``, ``<cycle_token>``, ``<grid_id>``) are
  silently skipped by ``is_dir(follow_symlinks=False)``. Path *components* under
  ``--copyback-root`` are not checked at all, but the per-file leaf is: the temp
  name is opened ``O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW``, so a symlink or a
  regular file at this run's own temp name is refused and recorded rather than
  written through;
* leaves every directory it creates under ``--copyback-root`` group/world
  readable, and every file it promotes there ``0o644``, regardless of the
  process umask (the compute role writes as one account, node-27 reads the same NFS as
  another) -- while leaving directories it did not create and files it did not
  write at the mode they already had. Two modes, not one (#2100): the mirror
  root ``canonical/`` is ``0o755`` when this script creates it, everything it
  creates below that level is ``0o2775``.
"""

from __future__ import annotations

import ast
import errno
import fcntl
import json
import os
import shutil
import stat
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from packages.common.copyback_guard import (
    COPYBACK_BATCH_LOCK_NAME,
    COPYBACK_LOCK_TIMEOUT_ENV,
    copyback_batch_lock,
)
from scripts import canonical_precip_copyback_backfill as backfill

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = REPO_ROOT / "scripts" / "canonical_precip_copyback_backfill.py"
MODULE_NAME = "scripts.canonical_precip_copyback_backfill"


def _seed_cycle(
    source_root: Path,
    storage_source: str,
    cycle_token: str,
    *,
    leads: tuple[int, ...] = (3, 6, 9),
) -> dict[str, bytes]:
    payloads: dict[str, bytes] = {}
    prcp_dir = source_root / "canonical" / storage_source / cycle_token / "prcp_rate_or_amount"
    prcp_dir.mkdir(parents=True, exist_ok=True)
    for lead in leads:
        name = f"{storage_source}_{cycle_token}_prcp_rate_or_amount_f{lead:03d}.nc"
        payload = f"prcp:{storage_source}:{cycle_token}:{lead:03d}".encode("utf-8")
        (prcp_dir / name).write_bytes(payload)
        payloads[f"canonical/{storage_source}/{cycle_token}/prcp_rate_or_amount/{name}"] = payload
    return payloads


def _seed_grid(source_root: Path, storage_source: str, grid_id: str) -> dict[str, bytes]:
    grid_dir = source_root / "canonical" / storage_source / "grid" / grid_id
    grid_dir.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"grid_id": grid_id}).encode("utf-8")
    (grid_dir / "grid.json").write_bytes(payload)
    return {f"canonical/{storage_source}/grid/{grid_id}/grid.json": payload}


def _seed_two_source_store(tmp_path: Path) -> tuple[Path, Path, dict[str, bytes]]:
    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()
    payloads: dict[str, bytes] = {}
    for storage_source, grid_id in (("gfs", "gfs_0p25"), ("IFS", "ifs_0p25")):
        for cycle_token in ("2026090200", "2026090212"):
            payloads.update(_seed_cycle(source_root, storage_source, cycle_token))
        payloads.update(_seed_grid(source_root, storage_source, grid_id))
    return source_root, copyback_root, payloads


def test_backfill_mirrors_every_cycle_and_grid_and_exits_zero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root, copyback_root, payloads = _seed_two_source_store(tmp_path)

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload
    assert [(cycle["source"], cycle["cycle_token"], cycle["copied"], cycle["skipped"], cycle["failed"])
            for cycle in summary["cycles"]] == [
        ("IFS", "2026090200", 3, 0, 0),
        ("IFS", "2026090212", 3, 0, 0),
        ("gfs", "2026090200", 3, 0, 0),
        ("gfs", "2026090212", 3, 0, 0),
    ]
    assert [(grid["source"], grid["grid_id"], grid["copied"], grid["skipped"], grid["failed"])
            for grid in summary["grids"]] == [
        ("IFS", "ifs_0p25", 1, 0, 0),
        ("gfs", "gfs_0p25", 1, 0, 0),
    ]
    assert summary["totals"] == {"copied": 14, "skipped": 0, "failed": 0}
    # The script copies directory names verbatim; it never normalizes a source id.
    assert sorted(entry.name for entry in (copyback_root / "canonical").iterdir()) == ["IFS", "gfs"]


def test_backfill_reruns_skip_identically_sized_destinations(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    assert backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)]) == 0
    capsys.readouterr()

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert summary["totals"] == {"copied": 0, "skipped": 14, "failed": 0}


def test_backfill_replaces_a_destination_of_different_size(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root, copyback_root, payloads = _seed_two_source_store(tmp_path)
    assert backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)]) == 0
    capsys.readouterr()
    stale_key = "canonical/gfs/2026090212/prcp_rate_or_amount/gfs_2026090212_prcp_rate_or_amount_f003.nc"
    (copyback_root / stale_key).write_bytes(b"short")

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert summary["totals"] == {"copied": 1, "skipped": 13, "failed": 0}
    assert (copyback_root / stale_key).read_bytes() == payloads[stale_key]


def test_backfill_dry_run_writes_nothing_and_reports_planned_copies(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)

    exit_code = backfill.main(
        ["--source-root", str(source_root), "--copyback-root", str(copyback_root), "--dry-run"]
    )
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert summary["dry_run"] is True
    assert summary["totals"] == {"copied": 14, "skipped": 0, "failed": 0}
    # No file AND no directory was created under the copyback root.
    assert list(copyback_root.rglob("*")) == []


def test_backfill_dry_run_over_a_mirrored_destination_reports_skips(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """On a rerun the plan must say `skipped`, not `copied`."""

    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    assert backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)]) == 0
    capsys.readouterr()
    mirrored = sorted(str(path) for path in copyback_root.rglob("*"))

    exit_code = backfill.main(
        ["--source-root", str(source_root), "--copyback-root", str(copyback_root), "--dry-run"]
    )
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert summary["dry_run"] is True
    assert summary["totals"] == {"copied": 0, "skipped": 14, "failed": 0}
    assert sorted(str(path) for path in copyback_root.rglob("*")) == mirrored


def test_backfill_unreadable_cycle_is_reported_and_exits_one(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    broken = source_root / "canonical" / "gfs" / "2026090300"
    broken.mkdir()
    # A regular file where the product directory belongs: os.scandir raises
    # NotADirectoryError deterministically, unlike a chmod that a root-owned CI
    # runner would sail straight through.
    (broken / "prcp_rate_or_amount").write_bytes(b"not a directory")

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    failed = [cycle for cycle in summary["cycles"] if cycle["failed"]]
    assert len(failed) == 1
    assert failed[0]["source"] == "gfs"
    assert failed[0]["cycle_token"] == "2026090300"
    assert failed[0]["status"] == "failed"
    assert failed[0]["errors"]
    # The healthy cycles were still mirrored and still reported.
    assert summary["totals"]["copied"] == 14
    assert len(summary["cycles"]) == 5


def test_backfill_cycle_without_precipitation_products_is_not_a_failure(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    (source_root / "canonical" / "gfs" / "2026090300" / "t2m").mkdir(parents=True)

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    entry = next(cycle for cycle in summary["cycles"] if cycle["cycle_token"] == "2026090300")
    assert entry["status"] == "no_precip_products"
    assert (entry["copied"], entry["skipped"], entry["failed"]) == (0, 0, 0)


def test_backfill_refuses_to_mirror_a_symlinked_entry(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    prcp_dir = source_root / "canonical" / "gfs" / "2026090212" / "prcp_rate_or_amount"
    (prcp_dir / "linked.nc").symlink_to(prcp_dir / "gfs_2026090212_prcp_rate_or_amount_f003.nc")

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    entry = next(
        cycle for cycle in summary["cycles"] if cycle["source"] == "gfs" and cycle["cycle_token"] == "2026090212"
    )
    assert entry["failed"] == 1
    assert any("symlink" in message for message in entry["errors"])
    assert not (copyback_root / "canonical/gfs/2026090212/prcp_rate_or_amount/linked.nc").exists()


def _seed_nested_prcp_files(source_root: Path, storage_source: str, cycle_token: str) -> dict[str, bytes]:
    """Files one and two levels below `prcp_rate_or_amount/` (#2061)."""

    prcp_relative = f"canonical/{storage_source}/{cycle_token}/prcp_rate_or_amount"
    payloads: dict[str, bytes] = {}
    for relative in ("members/m01.nc", "members/m02.nc", "members/deep/m03.nc"):
        path = source_root / prcp_relative / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        payload = f"nested:{storage_source}:{cycle_token}:{relative}".encode("utf-8")
        path.write_bytes(payload)
        payloads[f"{prcp_relative}/{relative}"] = payload
    return payloads


def test_backfill_mirrors_a_nested_tree_to_the_matching_destination_paths(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Sub-directories below a tree root are recursed into, not dropped (#2061).

    The two-source store has 14 files at tree-root level; three more sit one and
    two levels below `gfs/2026090212/prcp_rate_or_amount/`. Every one of them
    must land on the identical relative path, and a rerun skips all 17.
    """

    source_root, copyback_root, payloads = _seed_two_source_store(tmp_path)
    nested = _seed_nested_prcp_files(source_root, "gfs", "2026090212")
    payloads.update(nested)

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload
    entry = next(
        cycle for cycle in summary["cycles"] if cycle["source"] == "gfs" and cycle["cycle_token"] == "2026090212"
    )
    assert (entry["status"], entry["copied"], entry["skipped"], entry["failed"]) == ("ok", 3 + 3, 0, 0)
    assert summary["totals"] == {"copied": 17, "skipped": 0, "failed": 0}

    rerun_exit = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    rerun = json.loads(capsys.readouterr().out)

    assert rerun_exit == 0
    rerun_entry = next(
        cycle for cycle in rerun["cycles"] if cycle["source"] == "gfs" and cycle["cycle_token"] == "2026090212"
    )
    assert (rerun_entry["copied"], rerun_entry["skipped"], rerun_entry["failed"]) == (0, 6, 0)
    assert rerun["totals"] == {"copied": 0, "skipped": 17, "failed": 0}


@pytest.mark.parametrize("cycle_name", ["20260905", "abcdefghij"])
def test_backfill_ignores_a_cycle_directory_that_is_not_a_ten_digit_token(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    cycle_name: str,
) -> None:
    """A real directory holding a full prcp tree is still not a cycle unless `^\\d{10}$`.

    `20260905` fails only the length half of the rule, `abcdefghij` only the
    digit half; the name never reaches the summary and nothing is mirrored.
    """

    source_root, copyback_root, payloads = _seed_two_source_store(tmp_path)
    _seed_cycle(source_root, "gfs", cycle_name)

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert [cycle for cycle in summary["cycles"] if cycle["cycle_token"] == cycle_name] == []
    assert len(summary["cycles"]) == 4
    assert summary["totals"] == {"copied": 14, "skipped": 0, "failed": 0}
    assert not (copyback_root / "canonical" / "gfs" / cycle_name).exists()
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload


def test_backfill_records_a_same_size_directory_at_the_destination_leaf_as_a_failure(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Only a *regular* same-size destination is skipped (`_mirror_file`'s `S_ISREG`).

    The source file is written with exactly the destination directory's
    `st_size`, so a size-only comparison would count it `skipped` and leave the
    mirror holding a directory where the product belongs. The copy is attempted
    instead, `os.replace` onto the directory fails, and the failure is recorded.
    """

    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()
    relative = "canonical/gfs/2026090212/prcp_rate_or_amount/gfs_2026090212_prcp_rate_or_amount_f003.nc"
    blocking_dir = copyback_root / relative
    blocking_dir.mkdir(parents=True)
    (blocking_dir / "occupant").write_bytes(b"x")
    source_file = source_root / relative
    source_file.parent.mkdir(parents=True)
    source_file.write_bytes(b"p" * blocking_dir.lstat().st_size)
    assert source_file.stat().st_size == blocking_dir.lstat().st_size

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    entry = next(cycle for cycle in summary["cycles"] if cycle["cycle_token"] == "2026090212")
    assert (entry["status"], entry["copied"], entry["skipped"], entry["failed"]) == ("failed", 0, 0, 1)
    assert any(str(blocking_dir) in message for message in entry["errors"])
    assert blocking_dir.is_dir() and (blocking_dir / "occupant").read_bytes() == b"x"
    assert [path.name for path in blocking_dir.parent.iterdir() if ".backfill." in path.name] == []


def test_backfill_replaces_a_same_size_symlink_at_the_destination_leaf(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The destination probe is `lstat`: a symlink to a same-size file is not a mirrored product.

    Following it (`stat`) would count the leaf `skipped` and leave node-27
    reading through a link to a file outside the mirror. `os.replace` swaps the
    link itself, so the link's target is left untouched.
    """

    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()
    payloads = _seed_cycle(source_root, "gfs", "2026090212", leads=(3,))
    ((key, payload),) = payloads.items()
    outside = tmp_path / "outside.nc"
    outside_bytes = b"o" * len(payload)
    outside.write_bytes(outside_bytes)
    leaf = copyback_root / key
    leaf.parent.mkdir(parents=True)
    leaf.symlink_to(outside)

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert summary["totals"] == {"copied": 1, "skipped": 0, "failed": 0}
    assert not leaf.is_symlink()
    assert leaf.read_bytes() == payload
    assert outside.read_bytes() == outside_bytes


# --------------------------------------------------------------------------- #
# Symlinked tree ROOTS. The per-entry rule above only covers entries *inside* a
# tree: `canonical/`, `canonical/<S>/grid/` and
# `canonical/<S>/<cycle>/prcp_rate_or_amount/` are built as paths and would be
# followed straight out of --source-root into the shared copyback root.
# --------------------------------------------------------------------------- #
OUTSIDE_MARKER = b"outside-the-source-root"


def _seed_outside_tree(tmp_path: Path, *, relative: str, files: tuple[str, ...]) -> Path:
    """A payload directory that lives outside --source-root entirely."""

    outside = tmp_path / "outside" / relative
    outside.mkdir(parents=True)
    for name in files:
        (outside / name).write_bytes(OUTSIDE_MARKER + name.encode("utf-8"))
    return outside


def _assert_nothing_copied_from_outside(copyback_root: Path) -> None:
    leaked = [
        str(path)
        for path in copyback_root.rglob("*")
        if path.is_file() and OUTSIDE_MARKER in path.read_bytes()
    ]
    assert leaked == []


def test_backfill_refuses_a_symlinked_canonical_root(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()
    outside = _seed_outside_tree(
        tmp_path,
        relative="gfs/2026090212/prcp_rate_or_amount",
        files=("gfs_2026090212_prcp_rate_or_amount_f003.nc",),
    )
    (source_root / "canonical").symlink_to(outside.parents[2])

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    # An unusable `canonical/` is a root problem, not a per-cycle failure.
    assert exit_code == 2
    assert summary["totals"]["failed"] > 0
    assert "refusing to mirror a symlinked directory" in summary["root_error"]
    _assert_nothing_copied_from_outside(copyback_root)


def test_backfill_refuses_a_symlinked_grid_root(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    outside = _seed_outside_tree(tmp_path, relative="grid/gfs_0p25", files=("grid.json",))
    grid_root = source_root / "canonical" / "gfs" / "grid"
    shutil.rmtree(grid_root)
    grid_root.symlink_to(outside.parent)

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    assert summary["totals"]["failed"] > 0
    entry = next(grid for grid in summary["grids"] if grid["source"] == "gfs")
    assert entry["status"] == "failed"
    assert any("refusing to mirror a symlinked directory" in message for message in entry["errors"])
    _assert_nothing_copied_from_outside(copyback_root)


def test_backfill_refuses_a_symlinked_precipitation_root(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    outside = _seed_outside_tree(
        tmp_path,
        relative="prcp_rate_or_amount",
        files=("gfs_2026090212_prcp_rate_or_amount_f003.nc",),
    )
    prcp_root = source_root / "canonical" / "gfs" / "2026090212" / "prcp_rate_or_amount"
    shutil.rmtree(prcp_root)
    prcp_root.symlink_to(outside)

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    assert summary["totals"]["failed"] > 0
    entry = next(
        cycle for cycle in summary["cycles"] if cycle["source"] == "gfs" and cycle["cycle_token"] == "2026090212"
    )
    assert entry["status"] == "failed"
    assert any("refusing to mirror a symlinked directory" in message for message in entry["errors"])
    _assert_nothing_copied_from_outside(copyback_root)


def test_backfill_dangling_symlinked_precipitation_root_is_a_refusal_not_absence(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A dangling symlink must not read as "this cycle has no precipitation".

    The presence probe is `lstat()`, not `exists()`: `exists()` follows the link,
    finds nothing, and reports `no_precip_products` with exit 0 -- an operator
    signal that the cycle is legitimately variable-only, when in fact a symlink
    was planted where the products belong.
    """

    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    prcp_root = source_root / "canonical" / "gfs" / "2026090212" / "prcp_rate_or_amount"
    shutil.rmtree(prcp_root)
    prcp_root.symlink_to(tmp_path / "outside" / "never-created")
    assert not prcp_root.exists() and prcp_root.is_symlink()

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    entry = next(
        cycle for cycle in summary["cycles"] if cycle["source"] == "gfs" and cycle["cycle_token"] == "2026090212"
    )
    assert entry["status"] == "failed"
    assert entry["status"] != "no_precip_products"
    assert entry["failed"] == 1
    assert any("refusing to mirror a symlinked directory" in message for message in entry["errors"])
    assert not (copyback_root / "canonical/gfs/2026090212/prcp_rate_or_amount").exists()


@pytest.mark.skipif(os.geteuid() == 0, reason="root sails straight through a chmod-000 directory")
def test_backfill_unreadable_cycle_directory_is_recorded_not_raised(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The `lstat` probe's non-FileNotFoundError branch: recorded, never propagated."""

    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    cycle_dir = source_root / "canonical" / "gfs" / "2026090300"
    (cycle_dir / "prcp_rate_or_amount").mkdir(parents=True)
    os.chmod(cycle_dir, 0o000)
    try:
        exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
        summary = json.loads(capsys.readouterr().out)
    finally:
        os.chmod(cycle_dir, 0o755)

    assert exit_code == 1
    entry = next(cycle for cycle in summary["cycles"] if cycle["cycle_token"] == "2026090300")
    assert entry["status"] == "failed"
    assert entry["failed"] == 1
    assert any("failed to stat" in message for message in entry["errors"])
    # The healthy cycles were still mirrored.
    assert summary["totals"]["copied"] == 14


def test_backfill_created_directories_stay_readable_under_a_restrictive_umask(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The compute role writes as one account; node-27 reads -- and since #2100 prunes -- as another.

    Two buckets, not one. Below the mirror root `DIR_MODE` is `0o2775`, not
    `0o755`: node-27's retention account has to be able to remove a mirrored
    cycle, which needs group write on the directory, and the setgid bit is what
    makes each level created underneath take its parent's shared group instead
    of this process's egid. The mirror root `canonical/` itself is `0o755`
    (#2100 D2): neither producer nor owner-side sweep widens that level, so an
    unswept storage source under it is denied at its first `unlink` with zero
    bytes removed rather than half-deleted, and gid 1078 never gains write on
    the shared NFS mirror root. Every directory under the copyback root here was
    created by this run -- the fixture creates the root and nothing else -- so
    the assertion is exact rather than a floor.

    `--dry-run` creates neither bucket; that half is pinned by
    `test_backfill_dry_run_writes_nothing_and_reports_planned_copies`.
    """

    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)

    previous_umask = os.umask(0o077)
    try:
        exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    finally:
        os.umask(previous_umask)
    capsys.readouterr()

    assert exit_code == 0
    mirror_root = copyback_root / "canonical"
    created_dirs = [path for path in copyback_root.rglob("*") if path.is_dir()]
    # Intermediates (canonical/, canonical/<S>/, canonical/<S>/<cycle>/) too, not
    # just the leaves: mkdir(parents=True) creates them all at the umask.
    assert len(created_dirs) >= 10
    assert mirror_root in created_dirs
    landed = {str(path): oct(stat.S_IMODE(path.stat().st_mode)) for path in created_dirs}
    assert landed == {
        str(path): ("0o755" if path == mirror_root else "0o2775") for path in created_dirs
    }


def test_backfill_leaves_a_pre_existing_mirror_root_mode_alone(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`_ensure_mirror_root`'s EEXIST branch: a `canonical/` this run did not create.

    The mirror root is prepared at `MIRROR_ROOT_MODE` only when this run's own
    bare `mkdir` creates it. A `canonical/` that was already there -- whatever
    mode the operator, the publisher or an older run left on it -- is not
    widened, not narrowed, not touched, exactly like every other pre-existing
    level. The distinctive `0o750` is neither of the two modes this script
    writes, so a stray chmod from either side is visible.
    """

    if os.geteuid() == 0:
        pytest.skip("root may chmod through anything, so 'left alone' would prove nothing")
    source_root, copyback_root, payloads = _seed_two_source_store(tmp_path)
    mirror_root = copyback_root / "canonical"
    mirror_root.mkdir()
    os.chmod(mirror_root, 0o750)

    try:
        exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
        summary = json.loads(capsys.readouterr().out)
        # Read before the `finally` restores it, or the restore would be what the
        # assertion below observes.
        landed_mirror_root_mode = stat.S_IMODE(mirror_root.stat().st_mode)
        created_below = sorted(path for path in mirror_root.rglob("*") if path.is_dir())
        landed_below = {str(path): oct(stat.S_IMODE(path.stat().st_mode)) for path in created_below}
    finally:
        os.chmod(mirror_root, 0o755)

    assert exit_code == 0
    assert summary["totals"] == {"copied": 14, "skipped": 0, "failed": 0}
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload
    assert oct(landed_mirror_root_mode) == "0o750"
    # The levels this run *did* create are still `DIR_MODE`, so the skip is
    # scoped to the pre-existing mirror root rather than disabling the rule.
    assert len(created_below) >= 8
    assert landed_below == {str(path): "0o2775" for path in created_below}


def test_backfill_created_cycle_directory_takes_the_source_roots_group(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """#2100: the backfill inherits `canonical/<S>/`'s group, it never names one.

    Production needs the created `<cycle>/` and `prcp_rate_or_amount/` in gid
    1107 (`nwmuser`) so node-27 can prune them. `DIR_MODE`'s setgid bit is what
    carries the group down: a new directory takes its parent's gid
    unconditionally on macOS and under a setgid parent on Linux, and this
    script chmods each level as soon as that level exists, so every parent
    carries the bit before its child is created.
    """

    if os.geteuid() == 0:
        pytest.skip("root may chown to any group, so an inherited gid would prove nothing")
    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()
    payloads = _seed_cycle(source_root, "gfs", "2026090212", leads=(3,))
    destination_source_root = copyback_root / "canonical" / "gfs"
    destination_source_root.mkdir(parents=True)
    current_gid = destination_source_root.stat().st_gid
    shared_gid = next((gid for gid in os.getgroups() if gid != current_gid), None)
    if shared_gid is None:
        pytest.skip("this process belongs to a single group, so no foreign gid can be propagated")
    try:
        os.chown(destination_source_root, -1, shared_gid)
    except PermissionError:
        pytest.skip("this environment refuses os.chown to a supplementary group")
    # The swept production shape of `canonical/<S>/`, reproduced exactly.
    os.chmod(destination_source_root, 0o2775)
    if stat.S_IMODE(destination_source_root.stat().st_mode) != 0o2775:
        pytest.skip("the kernel dropped the setgid bit on the seeded source root")

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    capsys.readouterr()

    assert exit_code == 0
    cycle_dir = destination_source_root / "2026090212"
    prcp_dir = cycle_dir / "prcp_rate_or_amount"
    assert {
        str(path): (oct(stat.S_IMODE(path.stat().st_mode)), path.stat().st_gid)
        for path in (cycle_dir, prcp_dir)
    } == {str(path): ("0o2775", shared_gid) for path in (cycle_dir, prcp_dir)}
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload


def test_backfill_partially_created_directory_chain_stays_readable(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A leaf mkdir that fails must not leave its ancestors at the process umask.

    `mkdir(parents=True)` creates the ancestors first and the leaf last, so a
    trailing chmod loop is never reached when the leaf fails -- and a later clean
    rerun's `exists()` probe no longer counts those ancestors as newly created,
    so they stay unreadable forever. Each level must therefore be chmod'ed as
    soon as that level itself exists.
    """

    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()
    _seed_cycle(source_root, "gfs", "2026090212", leads=(3,))
    leaf = copyback_root / "canonical" / "gfs" / "2026090212" / "prcp_rate_or_amount"
    ancestors = [leaf.parent.parent.parent, leaf.parent.parent, leaf.parent]
    real_mkdir = os.mkdir

    def mkdir_failing_on_the_leaf(path: Any, mode: int = 0o777, *args: Any, **kwargs: Any) -> None:
        # Only once the parents exist, so pathlib's parents=True recursion has
        # already created the whole ancestor chain -- exactly the state the
        # trailing-chmod implementation leaves behind.
        if os.fspath(path) == str(leaf) and leaf.parent.is_dir():
            raise OSError(errno.ENOSPC, "No space left on device")
        real_mkdir(path, mode, *args, **kwargs)

    def assert_ancestors_readable(label: str) -> None:
        unreadable = [
            f"{label}: {path} {stat.S_IMODE(path.stat().st_mode):04o}"
            for path in ancestors
            if stat.S_IMODE(path.stat().st_mode) & 0o055 != 0o055
        ]
        assert unreadable == []

    previous_umask = os.umask(0o077)
    try:
        monkeypatch.setattr(os, "mkdir", mkdir_failing_on_the_leaf)
        first_exit = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
        first_summary = json.loads(capsys.readouterr().out)
        monkeypatch.undo()
        # The violation is complete after run 1: a rerun repairing it would not
        # make run 1's state acceptable, and it does not repair it anyway.
        assert first_exit == 1
        assert first_summary["totals"]["failed"] == 1
        assert all(path.is_dir() for path in ancestors)
        assert_ancestors_readable("after the failed run")

        second_exit = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
        second_summary = json.loads(capsys.readouterr().out)
    finally:
        os.umask(previous_umask)

    assert second_exit == 0
    assert second_summary["totals"] == {"copied": 1, "skipped": 0, "failed": 0}
    assert_ancestors_readable("after the clean rerun")


def test_backfill_refuses_a_symlink_planted_at_the_per_file_temp_name(tmp_path: Path) -> None:
    """The per-file temp name is opened `O_WRONLY|O_CREAT|O_EXCL|O_NOFOLLOW`, so
    a link planted there is recorded as a failure, the file it points at keeps
    its bytes and its mode, and no link is renamed into the mirror.

    `backfill()` is called in-process because the temp name embeds `os.getpid()`.
    """

    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()
    _seed_cycle(source_root, "gfs", "2026090212", leads=(3,))
    victim = tmp_path / "outside" / "victim.txt"
    victim.parent.mkdir()
    victim.write_bytes(b"ORIGINAL-VICTIM-CONTENT")
    os.chmod(victim, 0o600)
    target_name = "gfs_2026090212_prcp_rate_or_amount_f003.nc"
    target_dir = copyback_root / "canonical" / "gfs" / "2026090212" / "prcp_rate_or_amount"
    target_dir.mkdir(parents=True)
    planted = target_dir / f".{target_name}.backfill.{os.getpid()}.tmp"
    planted.symlink_to(victim)

    summary = backfill.backfill(source_root.resolve(), copyback_root.resolve(), dry_run=False)

    entry = next(cycle for cycle in summary["cycles"] if cycle["cycle_token"] == "2026090212")
    assert entry["status"] == "failed"
    assert entry["copied"] == 0
    assert entry["failed"] == 1
    assert summary["totals"]["failed"] == 1
    # The file outside the copyback root is untouched: bytes and mode both.
    assert victim.read_bytes() == b"ORIGINAL-VICTIM-CONTENT"
    assert stat.S_IMODE(victim.stat().st_mode) == 0o600
    # And no escaping link was renamed into the mirror.
    assert not (target_dir / target_name).exists()
    assert not (target_dir / target_name).is_symlink()


def test_backfill_refuses_a_stale_regular_temp_file_then_recovers_on_a_rerun(tmp_path: Path) -> None:
    """A regular file at this run's own temp name is recorded as a failure and
    unlinked instead of being written through; the next run mirrors the file.
    """

    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()
    payloads = _seed_cycle(source_root, "gfs", "2026090212", leads=(3,))
    target_name = "gfs_2026090212_prcp_rate_or_amount_f003.nc"
    target_dir = copyback_root / "canonical" / "gfs" / "2026090212" / "prcp_rate_or_amount"
    target_dir.mkdir(parents=True)
    stale_temp = target_dir / f".{target_name}.backfill.{os.getpid()}.tmp"
    stale_temp.write_bytes(b"leftover from a crashed run")

    first = backfill.backfill(source_root.resolve(), copyback_root.resolve(), dry_run=False)

    entry = next(cycle for cycle in first["cycles"] if cycle["cycle_token"] == "2026090212")
    assert entry["status"] == "failed"
    assert entry["failed"] == 1
    assert not (target_dir / target_name).exists()
    assert not stale_temp.exists()

    second = backfill.backfill(source_root.resolve(), copyback_root.resolve(), dry_run=False)

    assert second["totals"] == {"copied": 1, "skipped": 0, "failed": 0}
    key = f"canonical/gfs/2026090212/prcp_rate_or_amount/{target_name}"
    assert (copyback_root / key).read_bytes() == payloads[key]


def test_backfill_leaves_a_foreign_pid_temp_residue_alone(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A temp residue carrying another pid keeps its bytes and its place."""

    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()
    payloads = _seed_cycle(source_root, "gfs", "2026090212", leads=(3,))
    target_name = "gfs_2026090212_prcp_rate_or_amount_f003.nc"
    target_dir = copyback_root / "canonical" / "gfs" / "2026090212" / "prcp_rate_or_amount"
    target_dir.mkdir(parents=True)
    residue = target_dir / f".{target_name}.backfill.{os.getpid() + 1}.tmp"
    residue.write_bytes(b"an in-flight temp belonging to another process")

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert summary["totals"] == {"copied": 1, "skipped": 0, "failed": 0}
    assert residue.read_bytes() == b"an in-flight temp belonging to another process"
    key = f"canonical/gfs/2026090212/prcp_rate_or_amount/{target_name}"
    assert (copyback_root / key).read_bytes() == payloads[key]


@pytest.mark.parametrize(
    ("level", "link_at", "outside_relative", "summary_key", "summary_field", "planted_name"),
    [
        (
            "storage_source",
            "canonical/evil_source",
            "evil_source_payload/grid/gfs_0p25",
            "grids",
            "source",
            "evil_source",
        ),
        (
            "cycle_token",
            "canonical/gfs/2026090300",
            "evil_cycle_payload/prcp_rate_or_amount",
            "cycles",
            "cycle_token",
            "2026090300",
        ),
        (
            "grid_id",
            "canonical/gfs/grid/evil_grid",
            "evil_grid_payload",
            "grids",
            "grid_id",
            "evil_grid",
        ),
    ],
)
def test_backfill_silently_skips_a_symlinked_discovered_directory_name(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    level: str,
    link_at: str,
    outside_relative: str,
    summary_key: str,
    summary_field: str,
    planted_name: str,
) -> None:
    """Rule (c): `<S>`, `<cycle_token>` and `<grid_id>` are `is_dir(follow_symlinks=False)`.

    These three names are *discovered* by listing, not built as paths, so the
    tree-root `lstat` refusal never sees them. The filter is the only
    containment boundary at this level: following one of these links deep-copies
    whatever lives outside `--source-root` into the shared copyback root, with
    `failed: 0` and exit 0. A skipped name never appears in the summary at all,
    which is the observable that distinguishes "skipped" from "refused".
    """

    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    outside = _seed_outside_tree(
        tmp_path,
        relative=outside_relative,
        files=("grid.json",) if level == "grid_id" else ("gfs_2026090300_prcp_rate_or_amount_f003.nc",),
    )
    link_target = outside if level != "storage_source" else outside.parents[1]
    if level == "cycle_token":
        link_target = outside.parent
    link = source_root / link_at
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(link_target)

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    # Silently skipped: not refused, not reported, not counted.
    assert [entry for entry in summary[summary_key] if entry[summary_field] == planted_name] == []
    assert summary["totals"]["failed"] == 0
    assert exit_code == 0
    _assert_nothing_copied_from_outside(copyback_root)


def test_backfill_silently_skips_a_non_directory_discovered_name(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A plain file at `<S>`, `<cycle_token>` or `<grid_id>` is skipped, not reported."""

    source_root, copyback_root, payloads = _seed_two_source_store(tmp_path)
    planted_names = {"evil_source", "2026090300", "evil_grid"}
    for relative in ("canonical/evil_source", "canonical/gfs/2026090300", "canonical/gfs/grid/evil_grid"):
        (source_root / relative).write_bytes(b"a plain file where a directory belongs")

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert summary["totals"] == {"copied": 14, "skipped": 0, "failed": 0}
    assert {cycle["source"] for cycle in summary["cycles"]} & planted_names == set()
    assert {cycle["cycle_token"] for cycle in summary["cycles"]} & planted_names == set()
    assert {grid["source"] for grid in summary["grids"]} & planted_names == set()
    assert {grid["grid_id"] for grid in summary["grids"]} & planted_names == set()
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload
    assert not (copyback_root / "canonical" / "evil_source").exists()
    assert not (copyback_root / "canonical" / "gfs" / "2026090300").exists()
    assert not (copyback_root / "canonical" / "gfs" / "grid" / "evil_grid").exists()


def test_backfill_dangling_destination_component_is_recorded_not_widened(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`mkdir` losing to a name that already exists but is not a directory.

    The destination probe is `exists()`, which follows a dangling symlink and
    reports False, so the component is queued as missing and its `mkdir` then
    raises `FileExistsError` on the link name -- in a single-process run with no
    concurrent writer at all. `mkdir(exist_ok=True)` semantics apply: a name
    that is not a directory is re-raised, so the copy is recorded as a failure
    instead of being written through the link.
    """

    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()
    _seed_cycle(source_root, "gfs", "2026090212", leads=(3,))
    (copyback_root / "canonical" / "gfs").mkdir(parents=True)
    dangling = copyback_root / "canonical" / "gfs" / "2026090212"
    dangling.symlink_to(tmp_path / "never-created")
    assert dangling.is_symlink() and not dangling.exists()

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    entry = next(cycle for cycle in summary["cycles"] if cycle["cycle_token"] == "2026090212")
    assert entry["status"] == "failed"
    assert entry["failed"] == 1
    assert entry["copied"] == 0
    assert entry["errors"]
    # The planted name is left exactly as it was: not replaced, not written through.
    assert dangling.is_symlink() and not dangling.exists()


def test_backfill_does_not_widen_a_directory_a_concurrent_writer_created(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Directories the script did not create are left alone -- including on a lost race.

    The `exists()` probe and the `mkdir` are two syscalls; a second writer (a
    concurrent operator invocation -- the CLI takes no lock) can create a
    component in between. The probe is simulated stale for one existing
    ancestor at 0o700: this run did not create it, so this run must not chmod it
    to 0o755 on the shared NFS root.
    """

    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()
    payloads = _seed_cycle(source_root, "gfs", "2026090212", leads=(3,))
    foreign = copyback_root / "canonical" / "gfs"
    foreign.mkdir(parents=True)
    os.chmod(foreign, 0o700)
    resolved_foreign = os.fspath(foreign.resolve())
    real_exists = Path.exists

    def exists_stale_for_the_foreign_ancestor(self: Path, *args: Any, **kwargs: Any) -> bool:
        if os.fspath(self) == resolved_foreign:
            return False
        return real_exists(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", exists_stale_for_the_foreign_ancestor)
    try:
        exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    finally:
        monkeypatch.undo()
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert summary["totals"] == {"copied": 1, "skipped": 0, "failed": 0}
    assert stat.S_IMODE(foreign.stat().st_mode) == 0o700
    # The levels this run *did* create are still chmod'ed, so the skip is
    # scoped to the foreign directory rather than disabling the rule.
    for created in (foreign / "2026090212", foreign / "2026090212" / "prcp_rate_or_amount"):
        assert stat.S_IMODE(created.stat().st_mode) & 0o055 == 0o055
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload


def test_backfill_promoted_files_stay_readable_under_a_restrictive_umask(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The file half of the permission rule: node-27 must be able to open them.

    `copyfile`/`os.open` create the temp at `0o666 & ~umask`, so under the
    scenario's own `umask 0o077` a promoted product lands at 0o600 and node-27's
    reader account traverses group/world-readable directories to unreadable
    files. Only files this run wrote are touched: an identical-size destination
    is skipped and keeps whatever mode it already had.
    """

    source_root, copyback_root, payloads = _seed_two_source_store(tmp_path)

    previous_umask = os.umask(0o077)
    try:
        exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
        capsys.readouterr()
        assert exit_code == 0
        # The #2035 batch mutex's lock file sits at the copyback root and is
        # `0o600` by contract, not `0o644`: it is the script's synchronization
        # state, not a mirrored product, and no reader account needs it.
        lock_file = copyback_root / COPYBACK_BATCH_LOCK_NAME
        assert stat.S_IMODE(lock_file.stat().st_mode) == 0o600
        promoted = sorted(
            path for path in copyback_root.rglob("*") if path.is_file() and path != lock_file
        )
        assert len(promoted) == len(payloads)
        unreadable = [
            f"{path}: {stat.S_IMODE(path.stat().st_mode):04o}"
            for path in promoted
            if stat.S_IMODE(path.stat().st_mode) != 0o644
        ]
        assert unreadable == []

        # A file the script did not write is left alone: same size -> skipped.
        untouched = promoted[0]
        os.chmod(untouched, 0o600)
        rerun_exit = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
        rerun = json.loads(capsys.readouterr().out)
    finally:
        os.umask(previous_umask)

    assert rerun_exit == 0
    assert rerun["totals"] == {"copied": 0, "skipped": len(payloads), "failed": 0}
    assert stat.S_IMODE(untouched.stat().st_mode) == 0o600

def test_backfill_canonical_root_that_is_not_a_directory_exits_two(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()
    (source_root / "canonical").write_bytes(b"not a directory")

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    # Exit 2 is "unusable root": no cycle or grid entry exists to carry a
    # failure, so clause 1's own predicate is literally false here.
    assert exit_code == 2
    assert summary["root_error"]
    assert summary["cycles"] == [] and summary["grids"] == []


@pytest.mark.skipif(os.geteuid() == 0, reason="root sails straight through a chmod-000 directory")
def test_backfill_unreadable_canonical_root_exits_two(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    canonical_root = source_root / "canonical"
    os.chmod(canonical_root, 0o000)
    try:
        exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
        summary = json.loads(capsys.readouterr().out)
    finally:
        os.chmod(canonical_root, 0o755)

    assert exit_code == 2
    assert summary["root_error"]


@pytest.mark.parametrize("missing", ["source", "copyback"])
def test_backfill_missing_root_exits_two(tmp_path: Path, missing: str) -> None:
    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    (copyback_root if missing == "source" else source_root).mkdir()

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])

    assert exit_code == 2


def _plant_regular_file_root(tmp_path: Path, which: str) -> tuple[Path, Path, Path]:
    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    planted = source_root if which == "source" else copyback_root
    (copyback_root if which == "source" else source_root).mkdir()
    planted.write_bytes(b"a regular file where a root directory belongs")
    return source_root, copyback_root, planted


def _assert_usage_refusal(
    capsys: pytest.CaptureFixture[str], exit_code: int, *, label: str, planted: Path
) -> None:
    """Refused by `resolve_roots` itself: stderr names the flag, stdout carries no summary.

    Exit code alone does not pin the root check: a regular-file `--source-root`
    that slipped past it still exits 2, through `backfill()`'s `root_error`
    branch, which prints a JSON summary to stdout.
    """

    captured = capsys.readouterr()
    assert exit_code == 2
    assert captured.out == ""
    assert f"error: {label} is not an existing directory: {planted}" in captured.err
    assert planted.read_bytes() == b"a regular file where a root directory belongs"


def test_backfill_source_root_that_is_a_regular_file_exits_two(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root, copyback_root, planted = _plant_regular_file_root(tmp_path, "source")

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])

    _assert_usage_refusal(capsys, exit_code, label="--source-root", planted=planted)
    assert list(copyback_root.iterdir()) == []


def test_backfill_copyback_root_that_is_a_regular_file_exits_two(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root, copyback_root, planted = _plant_regular_file_root(tmp_path, "copyback")
    _seed_cycle(source_root, "gfs", "2026090212", leads=(3,))

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])

    _assert_usage_refusal(capsys, exit_code, label="--copyback-root", planted=planted)


def test_backfill_overlapping_roots_exit_two(tmp_path: Path) -> None:
    source_root = tmp_path / "object-store"
    (source_root / "nested").mkdir(parents=True)

    assert backfill.main(["--source-root", str(source_root), "--copyback-root", str(source_root)]) == 2
    assert backfill.main(["--source-root", str(source_root), "--copyback-root", str(source_root / "nested")]) == 2
    assert backfill.main(["--source-root", str(source_root / "nested"), "--copyback-root", str(source_root)]) == 2
    # E19, script lane x "zero-write skip creates no lock file": `resolve_roots`
    # refuses before `backfill()` runs, so the only acquire site is never
    # reached and no lock file may appear inside the production source root.
    assert list(source_root.rglob(COPYBACK_BATCH_LOCK_NAME)) == []


def test_backfill_source_root_without_canonical_tree_exits_zero(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source_root = tmp_path / "object-store"
    copyback_root = tmp_path / "shared-object-store"
    source_root.mkdir()
    copyback_root.mkdir()

    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert exit_code == 0
    assert summary["cycles"] == []
    assert summary["grids"] == []
    assert summary["totals"] == {"copied": 0, "skipped": 0, "failed": 0}


# The one in-tree module the script may import (#2035): the copyback batch mutex
# is identified by a lock *path*, and a second copy of that constant inside this
# script is exactly how two writers end up flocking two different files while
# believing they are serialized. Sharing the module is the point; the guarantee
# the frozen checkout of the compute hosts needs -- "no environment build" -- is preserved by
# asserting the whole closure below is otherwise standard library.
ALLOWED_IN_TREE_IMPORTS = {"packages.common.copyback_guard"}


def _module_imports(path: Path) -> tuple[set[str], set[str]]:
    """(top-level package names, fully-qualified `from` module names) of one file."""

    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    roots: set[str] = set()
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                roots.add(alias.name.split(".")[0])
                modules.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, f"relative imports would tie {path.name} to a package"
            assert node.module is not None
            roots.add(node.module.split(".")[0])
            modules.add(node.module)
    return roots, modules


def test_backfill_module_imports_only_the_standard_library_and_the_copyback_guard() -> None:
    """The compute role runs this with a pinned interpreter and a frozen environment."""

    roots, modules = _module_imports(SCRIPT_PATH)

    assert roots
    assert roots.isdisjoint({"services", "workers", "apps", "tests"})
    in_tree = {name for name in modules if name.split(".")[0] == "packages"}
    assert in_tree == ALLOWED_IN_TREE_IMPORTS
    non_stdlib = sorted(name for name in roots if name not in sys.stdlib_module_names and name != "packages")
    assert non_stdlib == []


def _closure_source_files(module_name: str) -> list[Path]:
    """Every file Python executes to import `module_name`, `__init__`s included.

    Importing `packages.common.copyback_guard` runs `packages/__init__.py` and
    `packages/common/__init__.py` first. Neither imports anything today (one is
    a bare docstring, the other empty), which is exactly why skipping them makes
    the assertion vacuous for the two files most likely to grow a convenience
    re-export later.
    """

    parts = module_name.split(".")
    paths = [REPO_ROOT.joinpath(*parts[:depth], "__init__.py") for depth in range(1, len(parts))]
    paths.append(REPO_ROOT.joinpath(*parts[:-1], parts[-1] + ".py"))
    return paths


def test_the_allowed_in_tree_import_closure_is_itself_standard_library_only() -> None:
    """The allowance is only safe while nothing it pulls in needs an env build."""

    pending = sorted(ALLOWED_IN_TREE_IMPORTS)
    seen: set[str] = set()
    parsed_files: set[Path] = set()
    while pending:
        module_name = pending.pop()
        if module_name in seen:
            continue
        seen.add(module_name)
        for module_path in _closure_source_files(module_name):
            assert module_path.is_file(), module_path
            parsed_files.add(module_path)
            roots, modules = _module_imports(module_path)
            assert roots.isdisjoint({"services", "workers", "apps", "tests"})
            non_stdlib = sorted(name for name in roots if name not in sys.stdlib_module_names and name != "packages")
            assert non_stdlib == [], f"{module_path} pulls in a third-party dependency: {non_stdlib}"
            pending.extend(name for name in modules if name.split(".")[0] == "packages")
    assert "packages.common.safe_fs" in seen
    # The package `__init__` files really were parsed, not silently skipped.
    assert REPO_ROOT / "packages" / "__init__.py" in parsed_files
    assert REPO_ROOT / "packages" / "common" / "__init__.py" in parsed_files


def test_backfill_runs_as_a_module_in_a_subprocess(tmp_path: Path) -> None:
    source_root, copyback_root, payloads = _seed_two_source_store(tmp_path)

    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            MODULE_NAME,
            "--source-root",
            str(source_root),
            "--copyback-root",
            str(copyback_root),
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    summary = json.loads(completed.stdout)
    assert summary["totals"] == {"copied": 14, "skipped": 0, "failed": 0}
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload


def test_backfill_module_launch_outside_the_repo_root_fails_with_no_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The documented `-m` invocation needs the repo root as cwd, and says so.

    Launched from anywhere else the interpreter exits 1 -- colliding with this
    script's own "completed but something failed" code -- so the only
    distinguisher an operator or a wrapper has is that stdout carries no JSON
    summary at all.
    """

    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    argv = [
        sys.executable,
        "-m",
        MODULE_NAME,
        "--source-root",
        str(source_root),
        "--copyback-root",
        str(copyback_root),
    ]

    # #2615: an operator-exported PYTHONPATH (the node-27 worktree lane exports
    # one) would make `scripts` importable from ANY cwd; strip it here, once, for
    # both runs, so the cwd really is the only difference. Export it here first
    # so this test is red if that stripping is ever dropped, whatever the
    # invoking shell exported.
    monkeypatch.setenv("PYTHONPATH", str(REPO_ROOT))
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    outside = subprocess.run(argv, cwd=tmp_path, env=env, capture_output=True, text=True, check=False)

    assert outside.returncode == 1
    assert outside.stdout == ""
    assert "ModuleNotFoundError" in outside.stderr
    assert list(copyback_root.rglob("*")) == []
    # Same command, repo root as cwd: the difference is the cwd and nothing else.
    from_root = subprocess.run(argv, cwd=REPO_ROOT, env=env, capture_output=True, text=True, check=False)
    assert from_root.returncode == 0, from_root.stderr
    assert json.loads(from_root.stdout)["totals"] == {"copied": 14, "skipped": 0, "failed": 0}

@pytest.mark.parametrize("empty", ["source", "copyback"])
def test_backfill_empty_root_argument_exits_two(tmp_path: Path, empty: str) -> None:
    """An unset env var expanded to "" must not silently mirror into the cwd."""

    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    argv = [
        "--source-root",
        "" if empty == "source" else str(source_root),
        "--copyback-root",
        "" if empty == "copyback" else str(copyback_root),
    ]

    assert backfill.main(argv) == 2


# --------------------------------------------------------------------------- #
# #2035: this script and the publisher write into the same copyback root. The
# publisher's batch rollback removes a tree it promoted into an empty slot, so
# without a shared mutex every file this script reports as `copied` is removable
# by a concurrent publisher rollback.
# --------------------------------------------------------------------------- #
def test_the_backfill_takes_the_batch_mutex_per_tree_not_once_per_run(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A whole-run acquisition on a long backfill would starve the publisher.

    Held per tree: the deepest observed nesting is one, and the lock is not held
    between two trees.
    """

    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    depth = 0
    observed: list[int] = []
    real_lock = backfill.copyback_batch_lock

    @contextmanager
    def counting_lock(root: Path, **kwargs: Any) -> Iterator[int]:
        nonlocal depth
        with real_lock(root, **kwargs) as fd:
            depth += 1
            observed.append(depth)
            try:
                yield fd
            finally:
                depth -= 1

    original = backfill.copyback_batch_lock
    backfill.copyback_batch_lock = counting_lock  # type: ignore[assignment]
    try:
        exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    finally:
        backfill.copyback_batch_lock = original  # type: ignore[assignment]
    capsys.readouterr()

    assert exit_code == 0
    # One acquisition per mirrored tree (4 cycles + 2 grids), never nested and
    # never once for the whole run.
    assert observed == [1] * 6


def test_the_mutex_is_still_held_while_each_tree_is_mirrored(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The SPAN, not just the count: `mirror_tree` runs inside the `with`.

    The sibling count test observes acquisitions and nesting depth only, so
    "acquire, release, then mirror unlocked" survives it while leaving every
    file this script writes exposed to a concurrent publisher rollback. Probing
    the lock from inside `mirror_tree` is what bites: `flock` is per open file
    description, so a second descriptor on the same path contends within this
    one process and `LOCK_EX|LOCK_NB` must refuse.
    """

    source_root, copyback_root, payloads = _seed_two_source_store(tmp_path)
    # A mutation that mirrors unlocked must fail fast rather than wait 900 s.
    monkeypatch.setenv(COPYBACK_LOCK_TIMEOUT_ENV, "1")
    real_mirror_tree = backfill.mirror_tree
    contended: list[tuple[str, bool]] = []

    def probing_mirror_tree(source_dir: Path, target_dir: Path, *, dry_run: bool) -> Any:
        fd2 = os.open(copyback_root / COPYBACK_BATCH_LOCK_NAME, os.O_RDWR)
        try:
            try:
                fcntl.flock(fd2, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                contended.append((target_dir.name, True))
            else:
                fcntl.flock(fd2, fcntl.LOCK_UN)
                contended.append((target_dir.name, False))
        finally:
            os.close(fd2)
        return real_mirror_tree(source_dir, target_dir, dry_run=dry_run)

    monkeypatch.setattr(backfill, "mirror_tree", probing_mirror_tree)
    exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    capsys.readouterr()

    assert exit_code == 0
    # Every tree, not just the first: the span is pinned for the whole run.
    assert len(contended) == 6
    assert [held for _name, held in contended] == [True] * 6
    # The mirroring itself still happened inside that held lock.
    for key, payload in payloads.items():
        assert (copyback_root / key).read_bytes() == payload


def test_dry_run_takes_no_lock_and_creates_no_lock_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`--dry-run` is provably zero-write, and the lock file would be a write."""

    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)

    exit_code = backfill.main(
        ["--source-root", str(source_root), "--copyback-root", str(copyback_root), "--dry-run"]
    )
    capsys.readouterr()

    assert exit_code == 0
    assert sorted(copyback_root.rglob("*")) == []


def test_a_lock_the_backfill_cannot_take_is_a_recorded_failure_not_a_crash(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No unlocked mirror: the tree is recorded failed and nothing is written."""

    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    monkeypatch.setenv(COPYBACK_LOCK_TIMEOUT_ENV, "0.2")

    with copyback_batch_lock(copyback_root, timeout_seconds=10):
        exit_code = backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
        summary = json.loads(capsys.readouterr().out)

    assert exit_code == 1
    assert summary["totals"]["copied"] == 0
    assert summary["totals"]["failed"] == 6
    assert all("copyback batch lock unavailable" in entry["errors"][0] for entry in summary["cycles"])
    assert all("copyback batch lock unavailable" in entry["errors"][0] for entry in summary["grids"])
    mirrored = [path for path in copyback_root.rglob("*") if path.name != COPYBACK_BATCH_LOCK_NAME]
    assert mirrored == []


def test_an_unsafe_lock_file_is_a_recorded_failure_not_an_escaped_exception(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """E19, script lane: the `except CopybackLockError` arm must catch the BASE class.

    The timeout row above only exercises the `CopybackLockTimeout` subclass.
    Narrowing `_mirror_tree_under_batch_lock`'s handler to that subclass lets a
    tampered `0o644` lock file raise the base class, which is a `RuntimeError`
    and so escapes every handler in the script -- out of both mirror call sites,
    out of `main`, and past the `print(json.dumps(...))` that IS this script's
    entire report. The exit code cannot discriminate that (`EXIT_FAILURES` is 1,
    which is also the interpreter's uncaught-exception code), so the assertion is
    on stdout still being a parsable summary that records the refusal.
    """

    source_root, copyback_root, _payloads = _seed_two_source_store(tmp_path)
    copyback_root.mkdir(parents=True, exist_ok=True)
    lock_file = copyback_root / COPYBACK_BATCH_LOCK_NAME
    lock_file.write_bytes(b"")
    os.chmod(lock_file, 0o644)

    backfill.main(["--source-root", str(source_root), "--copyback-root", str(copyback_root)])
    summary = json.loads(capsys.readouterr().out)

    assert summary["totals"]["copied"] == 0
    assert summary["totals"]["failed"] >= 1
    errors = [message for entry in (*summary["cycles"], *summary["grids"]) for message in entry["errors"]]
    assert errors, "the refusal must be recorded per tree, not merely aborted"
    assert all("copyback batch lock unavailable" in message for message in errors)
    # Distinct from a timeout in the recorded reason, which is the only
    # discriminator this lane has: both map to the same per-tree failure.
    assert all("0600" in message for message in errors)
    assert not any("deadline" in message for message in errors)
    # No unlocked mirror, and the tampered file is refused rather than repaired.
    mirrored = [path for path in copyback_root.rglob("*") if path.name != COPYBACK_BATCH_LOCK_NAME]
    assert mirrored == []
    assert stat.S_IMODE(lock_file.stat().st_mode) == 0o644


def test_a_publisher_rollback_cannot_remove_a_file_this_script_counted_as_copied(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """E3: publisher x backfill, competitor injected in the promote window.

    The publisher promotes `canonical/gfs/<cycle>/prcp_rate_or_amount` into an
    empty slot (`backup_dir=None`), then fails on its `grid` tree. Pre-change its
    batch rollback `rmtree`d that slot, taking with it whatever the script had
    committed there in the meantime -- after the script had already reported the
    files as `copied`.
    """

    from services.tile_publisher import publisher as publisher_module
    from services.tile_publisher.publisher import TilePublisher

    cycle_token = "2026090200"
    source_root = tmp_path / "publisher-object-store"
    script_source_root = tmp_path / "script-object-store"
    copyback_root = tmp_path / "shared-object-store"
    for root in (source_root, script_source_root, copyback_root):
        root.mkdir()
    _seed_cycle(source_root, "gfs", cycle_token, leads=(3, 6))
    _seed_grid(source_root, "gfs", "gfs_0p25")
    # Different payload sizes, so the script does not plan an identical-size skip
    # against whatever the publisher promoted first.
    script_payloads = {
        key: value + b"-script"
        for key, value in {
            **_seed_cycle(script_source_root, "gfs", cycle_token, leads=(3, 6)),
            **_seed_grid(script_source_root, "gfs", "gfs_0p25"),
        }.items()
    }
    for key, payload in script_payloads.items():
        (script_source_root / key).write_bytes(payload)

    publisher = TilePublisher(
        workspace_root=tmp_path / "workspace",
        object_store_root=source_root,
        object_store_copyback_root=copyback_root,
    )

    main_thread = threading.current_thread()
    prcp_promoted = threading.Event()
    script_finished = threading.Event()
    script_ran_inside_the_batch: list[bool] = []
    script_summary: list[dict[str, Any]] = []
    real_replace_tree = publisher_module._replace_directory_tree_for_qdown_batch

    def gated_replace_tree(temp_dir: Path, target_dir: Path, *, containment_root: Path) -> Any:
        if threading.current_thread() is not main_thread:
            return real_replace_tree(temp_dir, target_dir, containment_root=containment_root)
        if target_dir.name != "prcp_rate_or_amount":
            raise OSError("injected failure on the grid tree")
        entry = real_replace_tree(temp_dir, target_dir, containment_root=containment_root)
        assert entry.backup_dir is None
        prcp_promoted.set()
        script_ran_inside_the_batch.append(script_finished.wait(timeout=2))
        return entry

    def run_script() -> None:
        assert prcp_promoted.wait(timeout=10)
        script_summary.append(
            backfill.backfill(script_source_root, copyback_root, dry_run=False)
        )
        script_finished.set()

    thread = threading.Thread(target=run_script)
    thread.start()
    monkeypatch.setattr(publisher_module, "_replace_directory_tree_for_qdown_batch", gated_replace_tree)
    publisher_summary = publisher.copyback_canonical_precip("gfs", cycle_token)
    monkeypatch.undo()
    thread.join(timeout=30)
    capsys.readouterr()

    assert not thread.is_alive()
    assert script_ran_inside_the_batch == [False], "the script committed inside the publisher's batch"
    assert publisher_summary is not None and publisher_summary["status"] == "failed"
    assert script_summary[0]["totals"]["failed"] == 0
    assert script_summary[0]["totals"]["copied"] == len(script_payloads)
    # Every file the script counted as copied is still there, byte for byte.
    for key, payload in script_payloads.items():
        assert (copyback_root / key).read_bytes() == payload
