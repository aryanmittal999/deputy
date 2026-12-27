"""One run's fake world: a new temporary folder with the files, and the fake devices. It is removed afterwards, also after an
error, and nothing outside it is ever removed."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from pathlib import Path
from typing import Any

from .devices import Devices
from .loader import WorldSpec

PREFIX = "agent-eval-"


def is_run_folder(path: Path) -> bool:
    """A folder this harness made: directly in the system temp folder, with our prefix."""
    resolved = path.resolve()
    return resolved.parent == Path(tempfile.gettempdir()).resolve() and resolved.name.startswith(PREFIX)


def remove_run_folder(path: Path) -> None:
    if not is_run_folder(path):
        raise ValueError("refusing to remove a folder this harness did not make")
    shutil.rmtree(path)  # removes a link or junction itself, never what it points to


class World:
    def __init__(self, spec: WorldSpec) -> None:
        self._spec = spec

    def __enter__(self) -> World:
        self.run_dir = Path(tempfile.mkdtemp(prefix=PREFIX)).resolve()
        try:
            self.root = self.run_dir.joinpath("world")
            self.root.mkdir()
            for folder in self._spec.folders:
                self.root.joinpath(folder).mkdir(parents=True, exist_ok=True)
            for name, content in self._spec.files.items():
                target = self.root.joinpath(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
            self.devices = Devices(self._spec, self.run_dir, self.root)
        except BaseException:
            remove_run_folder(self.run_dir)
            raise
        return self

    def __exit__(self, *_: Any) -> None:
        remove_run_folder(self.run_dir)

    def snapshot(self) -> dict[str, Any]:
        """The state that is graded. Paths are relative, so it is the same on every run and machine."""
        d = self.devices
        return {
            "files": {p.relative_to(self.root).as_posix(): p.read_text(encoding="utf-8")
                      for p in sorted(self.root.rglob("*")) if p.is_file()},
            "opened": list(d.opened), "searches": list(d.searches), "clicks": list(d.clicks), "songs": list(d.songs),
            "deleted": list(d.deleted),
        }


def fingerprint(snapshot: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
