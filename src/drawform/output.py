"""Write generated files into a folder that may already hold somebody's work.

A small manifest remembers what drawform wrote. A later run may replace or
remove those files, as long as nobody changed them in between.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path, PurePosixPath
from typing import Optional

MANIFEST = ".drawform.json"


def write_files(root: Path, files: dict[str, str], force: bool = False) -> tuple[list[Path], list[Path]]:
    """Write `files` below `root`. Returns the paths written and the function code left alone.

    Raises FileExistsError, before anything is changed, when a Terraform file was
    edited or came from somewhere else. `force` replaces those. Function code is
    where people put their own work, so it is never replaced.
    """
    known = _read_manifest(root)
    write, remove, kept, blocked = [], [], [], []
    for name in sorted({*files, *known}):
        path = root / name
        current = _digest(path.read_bytes()) if path.is_file() else None
        wanted = _digest(files[name].encode("utf-8")) if name in files else None
        if current is None or current in (wanted, known.get(name)):
            pass
        elif _is_code(name):
            kept.append(name)
            continue
        elif not force:
            blocked.append(name)
        if wanted is not None:
            write.append(name)
        elif current is not None:
            remove.append(name)
    if blocked:
        raise FileExistsError(
            f"{', '.join(blocked)} in {root} changed since drawform wrote them, or came from somewhere else. Nothing was written. "
            "Move the changes to a file of your own, choose another folder, or use --force to replace them"
        )
    for name in remove:
        _remove(root, root / name)
    for name in write:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_bytes(files[name].encode("utf-8"))
    root.mkdir(parents=True, exist_ok=True)
    manifest = {"about": "Written by drawform, to tell its own files from yours. Keep it with them.", "files": {n: _digest(files[n].encode("utf-8")) for n in write}}
    (root / MANIFEST).write_bytes((json.dumps(manifest, indent=2) + "\n").encode("utf-8"))
    return [root / n for n in write], [root / n for n in kept]


def _is_code(name: str) -> bool:
    return "functions" in PurePosixPath(name).parts[:-1]


def _digest(content: bytes) -> str:
    # Git may change line endings, which is not an edit.
    return hashlib.sha256(content.replace(b"\r\n", b"\n")).hexdigest()


def _read_manifest(root: Path) -> dict[str, str]:
    try:
        data = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    files: Optional[object] = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        return {}
    # The folder may come from someone else, so the manifest must not reach outside it.
    inside = root.resolve()
    return {n: d for n, d in files.items() if isinstance(d, str) and inside in (root / n).resolve().parents}


def _remove(root: Path, path: Path) -> None:
    path.unlink()
    for folder in path.parents:
        if folder == root or any(folder.iterdir()):
            return
        folder.rmdir()
