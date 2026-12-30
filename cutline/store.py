"""Atomic sidecar persistence, revision backups, and undo."""

import contextlib
import copy
import hashlib
import json
import os
import re
import secrets
from pathlib import Path

from .errors import ConflictError, CutlineError, NotFoundError, StateError
from .model import (
    SCHEMA_VERSION, default_annotations, now_iso, validate_annotations,
    validate_project, validate_state,
)

REV_RE = re.compile(r"^r(\d+)$")


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def atomic_write_bytes(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{secrets.token_hex(4)}")
    try:
        with open(tmp, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def write_json(path, value):
    data = (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    atomic_write_bytes(path, data)


try:  # POSIX
    import fcntl as _fcntl
except ImportError:  # Windows
    _fcntl = None
    try:
        import msvcrt as _msvcrt
    except ImportError:
        _msvcrt = None


@contextlib.contextmanager
def project_lock(project):
    project.meta.mkdir(parents=True, exist_ok=True)
    lock_path = project.meta / ".lock"
    with open(lock_path, "a+") as fh:
        if _fcntl is not None:
            _fcntl.flock(fh.fileno(), _fcntl.LOCK_EX)
            try:
                yield
            finally:
                _fcntl.flock(fh.fileno(), _fcntl.LOCK_UN)
        elif _msvcrt is not None:
            fh.seek(0)
            if fh.read(1) == "":
                fh.write("0")
                fh.flush()
            fh.seek(0)
            _msvcrt.locking(fh.fileno(), _msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                fh.seek(0)
                _msvcrt.locking(fh.fileno(), _msvcrt.LK_UNLCK, 1)
        else:
            yield


def read_revisions(project):
    path = project.meta / "revisions.json"
    if not path.exists():
        return {"version": 1, "revisions": []}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("revisions"), list):
        raise StateError("revisions.json is corrupt: expected a revisions list")
    return data


def _next_revision_id(revisions):
    highest = 0
    for entry in revisions:
        m = REV_RE.match(str(entry.get("id", "")))
        if m:
            highest = max(highest, int(m.group(1)))
    return f"r{highest + 1:04d}"


def _blob_name(index):
    return f"blob-{index:04d}.bin"


def _restore_files(project, old_values):
    """Restore {relpath: bytes|None} atomically; None means delete."""
    for rel, data in old_values.items():
        target = project.root / rel
        if data is None:
            try:
                target.unlink()
            except FileNotFoundError:
                pass
        else:
            atomic_write_bytes(target, data)


def commit(
    project,
    action,
    *,
    state_mutator=None,
    annotations_mutator=None,
    file_mutator=None,
    apply=True,
    extra_note=None,
):
    """Apply a guarded edit, back up every touched file, and log a revision.

    state_mutator receives a deep copy of state and may mutate it in place.
    annotations_mutator receives a deep copy of annotations.json.
    file_mutator(project) returns {relative_path: bytes} for source edits
    (e.g. cut/scene rewrites). When state is also mutated and the managed
    layer is applied, the managed layer is regenerated on top of those source
    bytes (via managed.apply_state overrides) so both changes land together.
    On any failure, all files written so far are restored before the error.
    """
    if state_mutator is None and annotations_mutator is None and file_mutator is None:
        raise StateError("commit requires at least one mutator")
    from . import managed  # local import avoids a module cycle

    with project_lock(project):
        meta = project.meta
        project_data = project.load_project()
        validate_project(project_data)
        state_before = project.load_state()
        validate_state(project_data, state_before, check_overlaps=True)
        state_path = meta / "state.json"
        state_before_bytes = state_path.read_bytes() if state_path.exists() else None

        annotations_path = meta / "annotations.json"
        ann_before = None
        ann_before_bytes = None
        if annotations_mutator is not None or annotations_path.exists():
            ann_before = project.load_annotations()
            ann_before_bytes = annotations_path.read_bytes() if annotations_path.exists() else None

        state_after = copy.deepcopy(state_before)
        ann_after = copy.deepcopy(ann_before) if ann_before is not None else None

        if state_mutator is not None:
            result = state_mutator(state_after)
            if result is not None:
                state_after = result
            state_after["revision"] = int(state_before.get("revision", 0)) + 1
            state_after["updated_at"] = now_iso()
            validate_state(project_data, state_after, check_overlaps=True)
        if annotations_mutator is not None:
            result = annotations_mutator(ann_after)
            if result is not None:
                ann_after = result
            validate_annotations(ann_after)

        planned = {}
        # relpath -> new bytes (state.json and annotations.json handled below)
        source_edits = {}
        if file_mutator is not None:
            produced = file_mutator(project) or {}
            for rel, data in produced.items():
                rel_path = Path(rel)
                if rel_path.is_absolute() or ".." in rel_path.parts or not rel:
                    raise StateError(f"file_mutator returned an unsafe path: {rel!r}")
                if not isinstance(data, bytes):
                    raise StateError(f"file_mutator returned non-bytes for {rel}")
                source_edits[rel_path.as_posix()] = data
        if state_mutator is not None and apply:
            generated = managed.apply_state(project_data, state_after, project.root, overrides=source_edits)
            for rel, data in generated.items():
                if not isinstance(data, bytes):
                    raise StateError(f"Managed adapter returned non-bytes for {rel}")
                planned[rel] = data
        else:
            planned.update(source_edits)
        if state_mutator is not None:
            planned["state.json"] = (
                json.dumps(state_after, indent=2, ensure_ascii=False) + "\n"
            ).encode("utf-8")
        if annotations_mutator is not None:
            planned[".cutline/annotations.json"] = (
                json.dumps(ann_after, indent=2, ensure_ascii=False) + "\n"
            ).encode("utf-8")

        # Convert state path key to project-relative for revision bookkeeping.
        file_plan = {}
        for rel, new_bytes in planned.items():
            if rel == "state.json":
                abs_path = state_path
                rev_key = ".cutline/state.json"
            elif rel == ".cutline/annotations.json":
                abs_path = annotations_path
                rev_key = ".cutline/annotations.json"
            else:
                abs_path = project.root / rel
                rev_key = rel
            before_bytes = abs_path.read_bytes() if abs_path.exists() else None
            if before_bytes == new_bytes:
                continue
            file_plan[rev_key] = {"abs": abs_path, "before": before_bytes, "after": new_bytes}

        if not file_plan:
            # No file bytes changed (e.g. repeated annotations resolve on same status).
            result = {"unchanged": True, "state": state_after if state_mutator else state_before}
            if ann_after is not None:
                result["annotations"] = ann_after
            return result

        revisions_data = read_revisions(project)
        rev_id = _next_revision_id(revisions_data["revisions"])
        backup_dir = meta / "backups" / rev_id
        backup_dir.mkdir(parents=True, exist_ok=True)
        import shutil

        files_meta = {}
        try:
            for index, (rev_key, plan) in enumerate(file_plan.items()):
                backup_name = None
                if plan["before"] is not None:
                    backup_name = _blob_name(index)
                    atomic_write_bytes(backup_dir / backup_name, plan["before"])
                files_meta[rev_key] = {
                    "before_sha256": sha256_bytes(plan["before"]) if plan["before"] is not None else None,
                    "after_sha256": sha256_bytes(plan["after"]),
                    "backup": backup_name,
                    "existed": plan["before"] is not None,
                }
        except Exception:
            shutil.rmtree(backup_dir, ignore_errors=True)
            raise

        written = []
        try:
            for rev_key, plan in file_plan.items():
                atomic_write_bytes(plan["abs"], plan["after"])
                written.append(rev_key)
            entry = {
                "id": rev_id,
                "action": action,
                "at": now_iso(),
                "status": "applied",
                "files": files_meta,
                "state_revision": state_after.get("revision") if state_mutator is not None else state_before.get("revision"),
            }
            if extra_note:
                entry["note"] = extra_note
            revisions_data["revisions"].append(entry)
            write_json(meta / "revisions.json", revisions_data)
        except Exception:
            old_values = {
                key: (plan["before"] if plan["before"] is not None else None)
                for key, plan in file_plan.items()
                if key in written
            }
            try:
                _restore_files(project, old_values)
            finally:
                shutil.rmtree(backup_dir, ignore_errors=True)
            raise

        # Refresh derived code map after source edits. Never let an index
        # failure hide a committed edit; surface it as a warning in the result.
        index_error = None
        if apply and any(k not in (".cutline/state.json", ".cutline/annotations.json") for k in file_plan):
            try:
                from .indexer import reindex
                reindex(project)
            except Exception as exc:  # pragma: no cover - defensive path
                index_error = str(exc)

        result = {
            "revision": rev_id,
            "action": action,
            "files": sorted(file_plan),
            "state": state_after if state_mutator is not None else state_before,
        }
        if ann_after is not None:
            result["annotations"] = ann_after
        if index_error:
            result["warning"] = f"Managed layer applied but index refresh failed: {index_error}"
        return result


def undo(project, *, force=False):
    """Undo the latest applied revision after verifying file hashes."""
    with project_lock(project):
        revisions_data = read_revisions(project)
        entry = None
        for candidate in reversed(revisions_data["revisions"]):
            if candidate.get("status") == "applied":
                entry = candidate
                break
        if entry is None:
            raise NotFoundError("No applied revision to undo", code="nothing_to_undo")

        conflicts = []
        for rev_key, meta in entry["files"].items():
            target = project.root / rev_key
            current = sha256_file(target) if target.exists() else None
            if current != meta.get("after_sha256"):
                conflicts.append(rev_key)
        if conflicts and not force:
            raise ConflictError(
                "Undo refused because files changed after this revision: "
                + ", ".join(conflicts)
                + ". Re-run with --force only if you accept losing those outside changes.",
                details={"conflicts": conflicts, "revision": entry["id"]},
            )

        backup_dir = project.meta / "backups" / entry["id"]
        restore = {}
        for rev_key, meta in entry["files"].items():
            if meta.get("before_sha256") is None:
                restore[rev_key] = None
            else:
                backup_path = backup_dir / meta["backup"]
                if not backup_path.exists():
                    raise StateError(f"Backup missing for {rev_key} in revision {entry['id']}")
                data = backup_path.read_bytes()
                if sha256_bytes(data) != meta["before_sha256"]:
                    raise StateError(f"Backup for {rev_key} in revision {entry['id']} is corrupt")
                restore[rev_key] = data

        # Snapshot current bytes so a mid-restore failure can roll forward.
        current_values = {}
        for rev_key in restore:
            target = project.root / rev_key
            current_values[rev_key] = target.read_bytes() if target.exists() else None
        try:
            _restore_files(project, restore)
            entry["status"] = "undone"
            entry["undone_at"] = now_iso()
            write_json(project.meta / "revisions.json", revisions_data)
        except Exception:
            _restore_files(project, current_values)
            raise

        if any(k not in (".cutline/state.json", ".cutline/annotations.json") for k in restore):
            try:
                from .indexer import reindex
                reindex(project)
            except Exception:
                pass
        return {"undone": entry["id"], "action": entry.get("action"), "files": sorted(restore)}


def history(project):
    data = read_revisions(project)
    out = []
    for entry in data["revisions"]:
        out.append({
            "id": entry["id"],
            "action": entry.get("action"),
            "at": entry.get("at"),
            "status": entry.get("status", "applied"),
            "files": sorted(entry.get("files", {})),
            "undone_at": entry.get("undone_at"),
        })
    return list(reversed(out))
