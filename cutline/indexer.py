"""Derived code map: build and persist .cutline/index.json."""

from pathlib import Path

from .errors import EngineError
from .model import now_iso
from .store import write_json


def build_index(project_data, root):
    engine = project_data["engine"]
    entry = project_data["entry"]
    if engine == "hyperframes":
        from .adapters import hyperframes
        return hyperframes.scan(root, entry)
    if engine == "remotion":
        from .adapters import remotion
        return remotion.scan(
            root,
            entry,
            duration_override_ms=project_data["canvas"]["duration_ms"],
        )
    raise EngineError(f"Unsupported engine {engine!r}")


def reindex(project):
    project_data = project.load_project()
    index = build_index(project_data, project.root)
    index["indexed_at"] = now_iso()
    write_json(project.meta / "index.json", index)
    return index
