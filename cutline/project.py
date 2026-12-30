"""Project discovery, adopt/init, and sidecar loading."""

import json
from pathlib import Path

from .errors import InputError, NotFoundError, StateError
from .model import (
    default_annotations, default_project, default_state,
    validate_annotations, validate_project, validate_state,
)
from .store import write_json

META_NAME = ".cutline"
HYPERFRAMES_CANDIDATES = ("index.html", "src/index.html", "film/index.html")
REMOTION_CANDIDATES = ("src/Root.jsx", "src/Root.tsx", "Root.jsx", "Root.tsx")
AUDIO_CANDIDATES = (
    "assets/vo.mp3", "assets/vo.wav", "audio/vo.mp3", "audio/vo.wav",
    "public/audio/vo.mp3", "public/vo.mp3",
)


class Project:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.meta = self.root / META_NAME

    def __repr__(self):
        return f"Project({str(self.root)!r})"

    @classmethod
    def find(cls, start=None):
        raw = Path(start or ".").expanduser()
        path = raw.resolve()
        if path.is_file():
            path = path.parent
        candidates = [path]
        if path.name == META_NAME:
            candidates.insert(0, path.parent)
        else:
            candidates.extend(path.parents)
        for candidate in candidates:
            if (candidate / META_NAME / "project.json").is_file():
                return cls(candidate)
        raise NotFoundError(
            f"No Cutline project found from {raw}. Run inside a piece folder or pass -p DIR."
        )

    def _read_json(self, path, label):
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError as exc:
            raise StateError(f"Missing {label}: {path}") from exc
        except OSError as exc:
            raise StateError(f"Cannot read {label}: {exc}") from exc
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise StateError(f"{label} is not valid JSON: {exc}") from exc

    def load_project(self):
        data = self._read_json(self.meta / "project.json", "project.json")
        return validate_project(data)

    @property
    def data(self):
        return self.load_project()

    def load_state(self):
        project = self.load_project()
        state = self._read_json(self.meta / "state.json", "state.json")
        return validate_state(project, state, check_overlaps=False)

    def load_annotations(self):
        path = self.meta / "annotations.json"
        if not path.exists():
            return default_annotations()
        return validate_annotations(self._read_json(path, "annotations.json"))

    def load_index(self, *, refresh=False):
        path = self.meta / "index.json"
        if refresh or not path.exists():
            from .indexer import reindex
            return reindex(self)
        return self._read_json(path, "index.json")

    def load_issues(self):
        path = self.meta / "issues.json"
        if not path.exists():
            return None
        return self._read_json(path, "issues.json")

    def entry_path(self):
        project = self.load_project()
        return self.root / project["entry"]

    def audio_path(self):
        project = self.load_project()
        audio = project.get("audio")
        if not audio:
            return None
        return self.root / audio

    def relpath(self, path):
        path = Path(path).resolve()
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError as exc:
            raise InputError(f"Path is outside the piece folder: {path}") from exc


def detect_engine(root, requested="auto"):
    root = Path(root)
    hf_entry = next((c for c in HYPERFRAMES_CANDIDATES if (root / c).is_file() and _looks_like_hyperframes(root / c)), None)
    rem_entry = next((c for c in REMOTION_CANDIDATES if (root / c).is_file()), None)
    if requested == "auto":
        if hf_entry:
            return "hyperframes", hf_entry
        if rem_entry:
            return "remotion", rem_entry
        # An index.html that isn't valid HF is still the most useful error path.
        if (root / "index.html").is_file():
            return "hyperframes", "index.html"
        raise InputError(
            f"Could not detect an engine in {root}. Expected index.html with data-composition-id "
            f"or one of {', '.join(REMOTION_CANDIDATES)}."
        )
    if requested == "hyperframes":
        entry = hf_entry or ("index.html" if (root / "index.html").is_file() else None)
        if not entry:
            raise InputError(f"HyperFrames entry not found in {root} (looked for {', '.join(HYPERFRAMES_CANDIDATES)})")
        return "hyperframes", entry
    if requested == "remotion":
        if not rem_entry:
            raise InputError(f"Remotion Root not found in {root} (looked for {', '.join(REMOTION_CANDIDATES)})")
        return "remotion", rem_entry
    raise InputError("--engine must be auto, hyperframes, or remotion")


def _looks_like_hyperframes(path):
    try:
        head = path.read_text(encoding="utf-8", errors="replace")[:200000]
    except OSError:
        return False
    return "data-composition-id" in head


def _normalize_audio(root, explicit):
    root = Path(root).resolve()
    if not explicit:
        return None
    candidate = Path(explicit).expanduser()
    if not candidate.is_absolute():
        candidate = (root / candidate).resolve()
    else:
        candidate = candidate.resolve()
    if not candidate.is_file():
        # Also allow --audio relative to the caller's cwd if it points inside root.
        alt = (Path.cwd() / explicit).resolve()
        if alt.is_file():
            candidate = alt
        else:
            raise InputError(f"Audio file not found: {explicit}")
    try:
        rel = candidate.relative_to(root).as_posix()
    except ValueError as exc:
        raise InputError(
            f"Audio must live inside the piece folder so the inspector can serve it. "
            f"Copy {candidate} into {root}/assets/ and pass --audio assets/<name>."
        ) from exc
    return rel


def create_project(
    root,
    *,
    engine="auto",
    entry=None,
    width=None,
    height=None,
    fps=None,
    duration=None,
    audio=None,
    name=None,
    script=None,
):
    """Adopt an existing composition folder and write its .cutline sidecar."""
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise InputError(f"Piece folder does not exist: {root}")
    if (root / META_NAME / "project.json").exists():
        raise StateError(f"{root} is already a Cutline project (.cutline/project.json exists)")
    detected_engine, detected_entry = detect_engine(root, engine)
    if entry:
        entry_path = (root / entry).resolve()
        try:
            entry_path.relative_to(root)
        except ValueError as exc:
            raise InputError("--entry must be inside the piece folder") from exc
        if not entry_path.is_file():
            raise InputError(f"Entry file not found: {entry}")
        detected_entry = entry_path.relative_to(root).as_posix()

    warnings = []
    if detected_engine == "hyperframes":
        from .adapters import hyperframes
        index = hyperframes.scan(root, detected_entry)
        audio_detected = hyperframes.audio_relative_path(root, (index.get("audio") or {}).get("src"))
    else:
        from .adapters import remotion
        index = remotion.scan(root, detected_entry)
        audio_detected = (index.get("audio") or {}).get("src")
        warnings.extend(index.get("warnings") or [])

    idx_canvas = index.get("canvas") or {}
    cw = int(width or idx_canvas.get("width") or 1920)
    ch = int(height or idx_canvas.get("height") or 1080)
    cfps = int(fps or idx_canvas.get("fps") or 30)
    if cw <= 0 or ch <= 0 or cfps <= 0:
        raise InputError("Canvas width, height, and fps must be positive")

    explicit_audio = _normalize_audio(root, audio)
    audio_rel = explicit_audio or audio_detected
    if not audio_rel:
        for cand in AUDIO_CANDIDATES:
            if (root / cand).is_file():
                audio_rel = cand
                break

    duration_ms = int(round(float(duration) * 1000)) if duration is not None else index.get("duration_ms")
    if not duration_ms:
        if audio_rel:
            from .media import probe_audio
            duration_ms = probe_audio(root / audio_rel)["duration_ms"]
            warnings.append(f"Composition has no duration attribute; used audio length {duration_ms} ms.")
        else:
            raise InputError(
                "Could not determine duration. Pass --duration SECONDS or --audio PATH, "
                "or set data-duration on the root composition."
            )
    if duration_ms <= 0:
        raise InputError("Duration must be positive")

    if script:
        script_path = Path(script).expanduser()
        candidates = [script_path] if script_path.is_absolute() else [root / script_path, Path.cwd() / script_path]
        resolved = next((c.resolve() for c in candidates if c.is_file()), None)
        if resolved is None:
            raise InputError(f"Script file not found: {script}")
        try:
            script_rel = resolved.relative_to(root).as_posix()
        except ValueError as exc:
            raise InputError("--script must be a file inside the piece folder (relative path)") from exc

    project_data = default_project(
        detected_engine, detected_entry, cw, ch, cfps, duration_ms,
        audio=audio_rel, name=name or root.name, root=root,
    )
    if script:
        project_data["script"] = script_rel
    validate_project(project_data)

    meta = root / META_NAME
    meta.mkdir(parents=True, exist_ok=True)
    (meta / "backups").mkdir(exist_ok=True)
    (meta / "cache").mkdir(exist_ok=True)
    (meta / "cache" / ".gitignore").write_text("*\n!.gitignore\n", encoding="utf-8")
    write_json(meta / "project.json", project_data)
    state = default_state(project_data)
    write_json(meta / "state.json", state)
    write_json(meta / "annotations.json", default_annotations())
    write_json(meta / "revisions.json", {"version": 1, "revisions": []})
    project = Project(root)
    from .indexer import reindex
    index = reindex(project)
    return {
        "project": project_data,
        "warnings": warnings + (index.get("warnings") or []),
        "index": index,
        "project_dir": str(root),
    }
