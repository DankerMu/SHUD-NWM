from __future__ import annotations

import json
import os
import re
import shutil
import stat
import uuid
from contextlib import contextmanager, suppress
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping
from urllib.parse import urlparse

from packages.common.copyback_guard import (
    CopybackLockError,
    CopybackLockTimeout,
    copyback_batch_lock,
    ensure_traversable_copyback_directory,
)
from packages.common.provider_atomic import ProviderAtomicError
from packages.common.safe_fs import (
    SafeFilesystemError,
    directory_identity_no_follow,
    rmtree_no_follow,
)
from packages.common.state_manager import StateManagerError, merge_state_snapshot_index_copyback

SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
SAFE_OBJECT_KEY_RE = re.compile(r"^[A-Za-z0-9_.=/+-]+$")
STATE_INDEX_OBJECT_KEY = "scheduler/state-index/index-last.json"
REQUIRED_RUN_FILES = ("input/manifest.json",)


class RunTreeCopybackError(RuntimeError):
    def __init__(self, code: str, message: str, details: dict[str, Any]) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def copyback_run_trees(
    *,
    object_store_root: str | Path,
    copyback_root: str | Path | None,
    run_ids: Iterable[str],
    extra_object_keys: Iterable[str] | None = None,
    object_store_prefix: str = "s3://nhms",
) -> dict[str, Any] | None:
    if copyback_root is None or not str(copyback_root).strip():
        return None

    unique_run_ids = sorted({str(run_id).strip() for run_id in run_ids if str(run_id).strip()})
    object_root = _existing_directory(Path(object_store_root), "object_store_root")
    # #2035 Weakness B: this creates the copyback ROOT itself, and a `0o750` root
    # defeats traversal regardless of the levels below it.
    target_root = ensure_traversable_copyback_directory(Path(copyback_root)).resolve()

    # Sameness is filesystem identity, not the resolved path string: an aliased
    # root (bind mount, second mount point of one export) resolves to a
    # different string but is the same directory, and passing it through would
    # self-deadlock on the provider destination lock during the state-index
    # merge below (#1192).  Both operands are already resolved.
    if _directory_identity(object_root, "object_store_root") == _directory_identity(target_root, "copyback_root"):
        for run_id in unique_run_ids:
            _validate_run_tree(object_root / _run_key(run_id), run_id=run_id)
        return {
            "status": "skipped",
            "reason": "copyback_root_matches_object_store_root",
            "root": str(target_root),
            "run_ids": unique_run_ids,
        }
    if _paths_overlap(object_root, target_root):
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_ROOT_OVERLAP",
            "Object-store copyback root must not overlap OBJECT_STORE_ROOT.",
            {"object_store_root": str(object_root), "copyback_root": str(target_root)},
        )

    # #2035 Weakness A: this lane writes under the same shared
    # `NHMS_OBJECT_STORE_COPYBACK_ROOT` as the publisher's copyback batches, so it
    # takes the same mutex over its whole promote region. Acquired after the
    # identity and overlap guards above, so the `skipped` return creates no lock
    # file inside the object-store root.
    #
    # **Lock order: no nesting in either direction.** The batch mutex protects
    # directory-tree promotes only; `merge_state_snapshot_index_copyback` takes
    # `provider_destination_lock` with `blocking=True` and *no deadline*
    # (`packages/common/provider_atomic.py:219-222`), so running it inside this
    # region would make the batch mutex's own hold time unbounded and turn one
    # stalled provider lock into head-of-line blocking for every other copyback
    # writer under this root. It therefore runs **after** the `with` block has
    # fully released the mutex -- and no path acquires the batch mutex while
    # holding a provider lock, so the two never nest. This is safe because the
    # state index is a single file already serialized by its own provider-atomic
    # writer on a subtree disjoint from every tree this mutex protects, which is
    # exactly the exemption the `object-store-copyback-mutual-exclusion` spec
    # delta carries ("per-file provider-atomic copyback writers are exempt").
    state_index_source: Path | None = None
    with _run_tree_batch_lock(target_root):
        copied: list[dict[str, Any]] = []
        referenced_trees: dict[str, dict[str, Any]] = {}
        extra_objects: list[dict[str, Any]] = []
        total_files = 0
        total_bytes = 0
        for run_id in unique_run_ids:
            source = _validate_run_tree(object_root / _run_key(run_id), run_id=run_id)
            summary = _replace_tree(source=source, target=target_root / _run_key(run_id), containment_root=target_root)
            copied.append({"run_id": run_id, "object_key": _run_key(run_id), **summary})
            total_files += int(summary["file_count"])
            total_bytes += int(summary["byte_count"])
            for object_key in _referenced_object_tree_keys(source):
                if object_key in referenced_trees:
                    continue
                ref_source = _validate_object_tree(object_root / object_key, object_key=object_key)
                ref_target = target_root / object_key
                if object_key.startswith("models/") and ref_target.exists():
                    ref_summary = _reuse_immutable_model_tree(
                        source=ref_source,
                        target=ref_target,
                        object_key=object_key,
                    )
                else:
                    ref_summary = _replace_tree(
                        source=ref_source,
                        target=ref_target,
                        containment_root=target_root,
                    )
                referenced_trees[object_key] = {"object_key": object_key, **ref_summary}
                total_files += int(ref_summary["file_count"])
                total_bytes += int(ref_summary["byte_count"])
        for object_key in sorted({_safe_object_file_key(key) for key in extra_object_keys or [] if str(key).strip()}):
            source = _validate_object_file(object_root / object_key, object_key=object_key)
            if object_key == STATE_INDEX_OBJECT_KEY:
                # Deferred to after the mutex is released; see the lock-order
                # note above. Every other extra key is a cheap `_replace_file`
                # and stays inside, which keeps the split as small as possible.
                state_index_source = source
                continue
            summary = _replace_file(source=source, target=target_root / object_key, containment_root=target_root)
            extra_objects.append({"object_key": object_key, **summary})
            total_files += 1
            total_bytes += int(summary["byte_count"])

    if state_index_source is not None:
        object_key = STATE_INDEX_OBJECT_KEY
        try:
            state_summary = merge_state_snapshot_index_copyback(
                source_path=state_index_source,
                destination_path=target_root / object_key,
                reference_object_store_root=object_root,
                object_store_prefix=object_store_prefix,
                source_containment_root=object_root,
                destination_containment_root=target_root,
                authoritative_run_ids=unique_run_ids,
            )
        except (ProviderAtomicError, StateManagerError) as error:
            # The merge classifies itself: every provider raise point past
            # the destination compare-and-swap carries a phase saying so,
            # and it reaches here under either of two carriers -- the bare
            # provider error (lock release, #1193) or the state-manager
            # error that rewraps it with the phase kept in its evidence
            # (the whole replace/postread/rollback family, #1364).  The
            # discriminator is "not provably pre-commit", the same proof
            # philosophy the replay tool refuses on: only an audited
            # pre-commit raise point shows the shared index unchanged, so
            # any future phase lands on the safe side by default.  The
            # no-phase bucket lands on the fail-closed code, which is safe
            # not because a missing phase proves anything but because every
            # no-phase `_state_index_error` raise point in the merge call
            # graph sits before the destination compare-and-swap (audited
            # in this change's design D1); a future post-CAS raise MUST
            # carry a phase to land in the uncertain bucket.
            # `provider_restored_previous` (phase postcommit) is uncertain
            # too: the rollback verified, but the merged bytes were
            # briefly visible to concurrent readers, and the operator's
            # next step -- check the shared entry_count -- is the same.
            # Unchanged by #2035's lock split: the run trees are already
            # promoted when this fires, as they were when the merge ran inside
            # the mutex -- only the mutex differs (held then, released now),
            # and this lane has no batch rollback, so the observable outcome at
            # `chain_forecast_execution.py::_copyback_stage_run_trees` is the same either way.
            phase = getattr(error, "phase", None)
            if phase is None:
                evidence = getattr(error, "evidence", None)
                if isinstance(evidence, Mapping):
                    phase = evidence.get("phase")
            error_reason = getattr(error, "reason", None)
            if phase is not None and phase != "precommit":
                raise RunTreeCopybackError(
                    "OBJECT_STORE_COPYBACK_STATE_INDEX_COMMIT_UNCERTAIN",
                    (
                        "State-index copyback merge may have committed; the failure arose at "
                        f"or past the destination compare-and-swap (phase={phase})."
                    ),
                    {"object_key": object_key, "error": str(error), "error_reason": error_reason},
                ) from error
            raise RunTreeCopybackError(
                "OBJECT_STORE_COPYBACK_STATE_INDEX_FAILED",
                "State-index copyback merge failed closed.",
                {"object_key": object_key, "error": str(error), "error_reason": error_reason},
            ) from error
        summary = {
            "file_count": 1,
            "byte_count": int((target_root / object_key).stat().st_size),
            "merge": state_summary,
        }
        extra_objects.append({"object_key": object_key, **summary})
        total_files += 1
        total_bytes += int(summary["byte_count"])
        # The in-lock loop appended in sorted key order; keep that contract now
        # that one key is settled out of band.
        extra_objects.sort(key=lambda item: str(item["object_key"]))

    return {
        "status": "copied",
        "root": str(target_root),
        "run_ids": unique_run_ids,
        "file_count": total_files,
        "byte_count": total_bytes,
        "runs": copied,
        "referenced_trees": list(referenced_trees.values()),
        "extra_objects": extra_objects,
    }


@contextmanager
def _run_tree_batch_lock(target_root: Path) -> Iterator[int]:
    """Hold the shared copyback batch mutex, as this lane's own error type (#2035).

    `_copyback_stage_run_trees` (`chain_forecast_execution.py`) catches only
    `RunTreeCopybackError`, and this lane sits on a stage the cycle reaches on
    the hot path, so a foreign exception type escaping from here would be an
    uncaught exception there. How often this lane acquires, and how that sizes
    the deadline, is stated once beside
    `copyback_guard.DEFAULT_COPYBACK_LOCK_TIMEOUT_SECONDS`.

    Accepted consequence, recorded rather than hidden: that handler
    re-raises as `OrchestratorError` from inside the `result_status ==
    "succeeded"` branch of `_after_cycle_stage_terminal`, so a lock timeout in
    this lane skips the stage's `update_forecast_cycle_status` exactly as every
    other run-tree copyback failure already does. This change adds one more way
    to reach that existing contract; it does not widen it.
    """

    try:
        with copyback_batch_lock(target_root) as fd:
            yield fd
    except CopybackLockTimeout as error:
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_LOCK_TIMEOUT",
            "Timed out waiting for the object-store copyback batch lock.",
            {"copyback_root": str(target_root), "error": str(error)},
        ) from error
    except CopybackLockError as error:
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_LOCK_UNSAFE",
            "Object-store copyback batch lock is unsafe or unavailable.",
            {"copyback_root": str(target_root), "error": str(error)},
        ) from error


def _run_key(run_id: str) -> str:
    if not SAFE_RUN_ID_RE.fullmatch(run_id) or run_id in {".", ".."}:
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_UNSAFE_RUN_ID",
            "Run id is unsafe for object-store copyback.",
            {"run_id": run_id},
        )
    return f"runs/{run_id}"


def _existing_directory(path: Path, field: str) -> Path:
    try:
        resolved = path.expanduser().resolve(strict=False)
        if not resolved.is_dir():
            raise FileNotFoundError(str(resolved))
        _reject_symlink_ancestors(resolved)
        return resolved
    except (OSError, SafeFilesystemError) as error:
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_ROOT_UNAVAILABLE",
            "Object-store root is unavailable for run-tree copyback.",
            {field: str(path), "error": str(error)},
        ) from error


def _directory_identity(path: Path, field: str) -> tuple[int, int]:
    """Filesystem identity of an already-resolved root, or the existing refusal.

    Both operands of the identity comparison probe through here, so the message
    has to name the one that actually failed -- an operator told "object-store
    root" while the copyback root is the broken mount debugs the wrong side
    (#1192).  The code stays the shared `OBJECT_STORE_COPYBACK_ROOT_UNAVAILABLE`.
    """

    try:
        return directory_identity_no_follow(path)
    except (OSError, SafeFilesystemError) as error:
        operand = "Object-store copyback root" if field == "copyback_root" else "Object-store root"
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_ROOT_UNAVAILABLE",
            f"{operand} is unavailable for run-tree copyback.",
            {field: str(path), "error": str(error)},
        ) from error


def _validate_run_tree(source: Path, *, run_id: str) -> Path:
    try:
        if not source.is_dir():
            raise FileNotFoundError(str(source))
        _reject_symlink_ancestors(source)
        for required in REQUIRED_RUN_FILES:
            path = source / required
            if not path.is_file() or path.is_symlink():
                raise FileNotFoundError(str(path))
    except (OSError, SafeFilesystemError) as error:
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_SOURCE_MISSING",
            "Run products are missing or unsafe in the object-store staging root.",
            {"run_id": run_id, "object_key": _run_key(run_id), "source": str(source), "error": str(error)},
        ) from error
    return source


def _validate_object_tree(source: Path, *, object_key: str) -> Path:
    try:
        if not source.is_dir():
            raise FileNotFoundError(str(source))
        _reject_symlink_ancestors(source)
    except (OSError, SafeFilesystemError) as error:
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_REFERENCED_TREE_MISSING",
            "A run referenced an object-store tree that is missing or unsafe in the staging root.",
            {"object_key": object_key, "source": str(source), "error": str(error)},
        ) from error
    return source


def _safe_object_file_key(value: str) -> str:
    key = str(value).strip().strip("/")
    parts = [part for part in key.split("/") if part]
    if not parts or any(part in {".", ".."} for part in parts) or not SAFE_OBJECT_KEY_RE.fullmatch(key):
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_UNSAFE_OBJECT_KEY",
            "Object key is unsafe for object-store copyback.",
            {"object_key": value},
        )
    return "/".join(parts)


def _validate_object_file(source: Path, *, object_key: str) -> Path:
    try:
        if not source.is_file() or source.is_symlink():
            raise FileNotFoundError(str(source))
        _reject_symlink_ancestors(source)
        info = source.stat()
        if not stat.S_ISREG(info.st_mode):
            raise FileNotFoundError(str(source))
    except (OSError, SafeFilesystemError) as error:
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_OBJECT_MISSING",
            "An extra object-store file is missing or unsafe in the staging root.",
            {"object_key": object_key, "source": str(source), "error": str(error)},
        ) from error
    return source


def _referenced_object_tree_keys(run_tree: Path) -> list[str]:
    keys: set[str] = set()
    for path in (run_tree / "input" / "manifest.json", run_tree / "input" / "forcing_domain_handoff.json"):
        if not path.is_file() or path.is_symlink():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            continue
        for value in _walk_strings(payload):
            object_key = _object_tree_key_from_uri(value)
            if object_key:
                keys.add(object_key)
    return sorted(keys)


def _walk_strings(value: Any) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for child in value.values():
            yield from _walk_strings(child)
    elif isinstance(value, list | tuple):
        for child in value:
            yield from _walk_strings(child)


def _object_tree_key_from_uri(value: str) -> str | None:
    parsed = urlparse(value)
    if parsed.scheme and parsed.scheme != "s3":
        return None
    key = parsed.path.lstrip("/") if parsed.scheme == "s3" else value.strip("/")
    if not key or not SAFE_OBJECT_KEY_RE.fullmatch(key):
        return None
    parts = [part for part in key.split("/") if part]
    if len(parts) >= 5 and parts[0] == "forcing":
        return "/".join(parts[:5])
    if len(parts) >= 3 and parts[0] == "models":
        if "package" in parts[1:]:
            package_index = parts.index("package", 1)
            if package_index >= 3:
                return "/".join(parts[:package_index])
        return "/".join(parts[:3])
    return None


def _reuse_immutable_model_tree(*, source: Path, target: Path, object_key: str) -> dict[str, Any]:
    _validate_object_tree(target, object_key=object_key)
    identity_relative_path = next(
        (
            relative
            for relative in (Path("package/manifest.json"), Path("manifest.json"))
            if (source / relative).is_file() and not (source / relative).is_symlink()
        ),
        None,
    )
    if identity_relative_path is None:
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_MODEL_IDENTITY_MISSING",
            "An immutable model tree is missing its identity manifest.",
            {"object_key": object_key, "source": str(source)},
        )
    source_identity = _validate_object_file(
        source / identity_relative_path,
        object_key=f"{object_key}/{identity_relative_path.as_posix()}",
    )
    target_identity = _validate_object_file(
        target / identity_relative_path,
        object_key=f"{object_key}/{identity_relative_path.as_posix()}",
    )
    if source_identity.read_bytes() != target_identity.read_bytes():
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_MODEL_IDENTITY_MISMATCH",
            "An existing immutable model tree does not match the staged model identity.",
            {
                "object_key": object_key,
                "source_identity": str(source_identity),
                "target_identity": str(target_identity),
            },
        )
    return {
        "status": "reused",
        "reason": "immutable_model_identity_matches",
        "file_count": 0,
        "byte_count": 0,
    }


def _replace_tree(*, source: Path, target: Path, containment_root: Path) -> dict[str, Any]:
    """Promote one run tree, under the caller's batch mutex.

    #2035 record: this function has the same `exists -> rename-to-backup ->
    promote` window as the publisher's `_replace_directory_tree_for_qdown_batch`,
    but its recovery is guarded -- `if backup.exists() and not target.exists()`
    below. With a competitor's tree already in place that predicate is false, so
    it neither restores its own stale backup over the competitor nor `rmtree`s
    the competitor's tree; the loser gets a spurious failure. It is brought under
    `copyback_batch_lock` anyway (`copyback_run_trees`), because it writes under
    the same shared copyback root.

    That terminal state was NOT always benign (#2237): the backup used to be
    removed in `finally` even when the restore failed or was never attempted,
    destroying the only copy of the old tree. The backup is now removed only
    once the target is known to be in place -- after a successful promote, or
    implicitly by a successful restore. The restore is attempted before the temp
    cleanup, whose own failure is suppressed, and a backup that could not be put
    back is kept and named in the raised `RunTreeCopybackError`
    (`_raise_if_backup_retained`).
    """

    parent = ensure_traversable_copyback_directory(target.parent, containment_root=containment_root)
    temp = parent / f".{target.name}.copyback-{uuid.uuid4().hex}.tmp"
    backup = parent / f".{target.name}.copyback-{uuid.uuid4().hex}.backup"
    try:
        summary = _copy_tree_no_symlinks(source, temp)
        if target.exists():
            os.replace(target, backup)
        os.replace(temp, target)
    except Exception as error:
        restored = False
        restore_error: OSError | None = None
        if backup.exists() and not target.exists():
            try:
                os.replace(backup, target)
                restored = True
            except OSError as caught:
                restore_error = caught
        with suppress(OSError, SafeFilesystemError):
            rmtree_no_follow(temp, containment_root=containment_root, missing_ok=True)
        _raise_if_backup_retained(error, target=target, backup=backup, restored=restored, restore_error=restore_error)
        raise
    rmtree_no_follow(backup, containment_root=containment_root, missing_ok=True)
    return summary


def _replace_file(*, source: Path, target: Path, containment_root: Path) -> dict[str, Any]:
    """Promote one file under the caller's batch mutex; same backup lifecycle as `_replace_tree`."""

    parent = ensure_traversable_copyback_directory(target.parent, containment_root=containment_root)
    temp = parent / f".{target.name}.copyback-{uuid.uuid4().hex}.tmp"
    backup = parent / f".{target.name}.copyback-{uuid.uuid4().hex}.backup"
    info = source.stat()
    try:
        shutil.copy2(source, temp)
        if target.exists():
            os.replace(target, backup)
        os.replace(temp, target)
    except Exception as error:
        restored = False
        restore_error: OSError | None = None
        if backup.exists() and not target.exists():
            try:
                os.replace(backup, target)
                restored = True
            except OSError as caught:
                restore_error = caught
        with suppress(OSError):
            temp.unlink(missing_ok=True)
        _raise_if_backup_retained(error, target=target, backup=backup, restored=restored, restore_error=restore_error)
        raise
    backup.unlink(missing_ok=True)
    return {"file_count": 1, "byte_count": int(info.st_size)}


def _raise_if_backup_retained(
    error: Exception,
    *,
    target: Path,
    backup: Path,
    restored: bool,
    restore_error: OSError | None,
) -> None:
    """Name a backup that was neither promoted over nor restored, and keep it.

    Only reachable after the rename-to-backup, so `error` is a promote failure,
    never a copy failure (the copy runs before any backup exists). A restore
    that succeeded leaves no backup and re-raises the original error unchanged.
    """

    if restored or not backup.exists():
        return
    raise RunTreeCopybackError(
        "OBJECT_STORE_COPYBACK_BACKUP_RETAINED",
        "Run-tree copyback failed and the replaced target's backup could not be restored; it was kept.",
        {
            "target": str(target),
            "backup_path": str(backup),
            "error": str(error),
            "restore_error": None if restore_error is None else str(restore_error),
        },
    ) from error


def _copy_tree_no_symlinks(source: Path, target: Path) -> dict[str, Any]:
    file_count = 0
    byte_count = 0
    for current_root, dirs, files in os.walk(source, followlinks=False):
        current = Path(current_root)
        _reject_symlink(current)
        relative = current.relative_to(source)
        destination_dir = target / relative
        # ACL-mask-preserving BY CONSTRUCTION -- do not "fix" this into
        # `ensure_directory_no_follow` (#1513).  The copyback tree's shared root
        # (`runs/`) carries a `default:user:nwm:rwx` POSIX ACL, and when such an
        # ACL is present the umask is ignored and any explicit mode passed to
        # `mkdir` clamps the inherited ACL *mask* instead -- degrading that grant
        # to `#effective:r-x`.  A mode-less `mkdir` lets the ACL supply the mode
        # and leaves `mask::rwx` intact.
        #
        # Do NOT go looking for a live consumer of that grant: there is none
        # today (`find` reports zero nwm-owned entries under `runs/`; the compute role is
        # the sole writer and node-27 only reads).  The point is that this site
        # is already on the correct side of the incompatibility if one ever
        # appears, not that something depends on it right now.
        destination_dir.mkdir(parents=True, exist_ok=True)
        for dirname in list(dirs):
            _reject_symlink(current / dirname)
        for filename in files:
            src = current / filename
            _reject_symlink(src)
            info = src.stat()
            if not stat.S_ISREG(info.st_mode):
                raise RunTreeCopybackError(
                    "OBJECT_STORE_COPYBACK_UNSAFE_SOURCE",
                    "Run product source contains a non-regular file.",
                    {"source": str(src)},
                )
            shutil.copy2(src, destination_dir / filename)
            file_count += 1
            byte_count += int(info.st_size)
    return {"file_count": file_count, "byte_count": byte_count}


def _reject_symlink(path: Path) -> None:
    if path.is_symlink():
        raise RunTreeCopybackError(
            "OBJECT_STORE_COPYBACK_UNSAFE_SOURCE",
            "Run product source contains a symlink.",
            {"source": str(path)},
        )


def _reject_symlink_ancestors(path: Path) -> None:
    current = Path(path.anchor)
    for part in path.parts[1:]:
        current = current / part
        _reject_symlink(current)


def _paths_overlap(left: Path, right: Path) -> bool:
    try:
        left.relative_to(right)
        return True
    except ValueError:
        pass
    try:
        right.relative_to(left)
        return True
    except ValueError:
        return False
