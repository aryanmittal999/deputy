"""Files in the user's folders.

Limits, all checked in prepare() BEFORE policy, approval or any action:
- every path must resolve (links followed) inside one of the roots it was given; never the root
  folder itself for move/delete; system folders are never reachable.
- move/copy never overwrite.
- files.delete is "irreversible" (always asks) and only ever moves to the Recycle Bin. This
  file contains no permanent-delete call at all; a test checks that.
- files.move / files.copy leave an undo record; files.undo_last reverses the latest one
  (a move goes back; a copy goes to the Recycle Bin, after asking).
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from agent.connectors.base import Connector, Target, ToolError, ToolSpec

PATH_ARGS = {"files.move": ("src", "dest"), "files.copy": ("src", "dest"),
             "files.delete": ("path",), "files.search": ("folder",)}


class FileOpLog(Protocol):
    """Where undo records live (agent.records.Records implements this)."""

    def add_file_op(self, op: str, src: str, dest: str, keep: int = 50) -> int: ...
    def last_file_op(self) -> dict[str, Any] | None: ...
    def mark_file_op_undone(self, op_id: int) -> None: ...


class FilesConnector(Connector):
    name = "files"

    def __init__(
        self,
        roots: list[str | Path],
        *,
        recycle: Callable[[Path], None],
        max_results: int = 30,
        max_scanned: int = 50_000,
        undo_log: FileOpLog | None = None,
        undo_history: int = 50,
    ) -> None:
        self._undo = undo_log
        self._undo_keep = undo_history
        self._roots = [Path(os.path.expanduser(str(r))).resolve() for r in roots]
        self._recycle = recycle  # the ONLY way this connector deletes anything
        self._max_results = max_results
        self._max_scanned = max_scanned

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(name="files.search", risk="read", params={"query": "part of the name", "folder": "optional"},
                     description="Find files by name in the user's folders"),
            ToolSpec(name="files.move", risk="act", params={"src": "file or folder", "dest": "folder or new path"},
                     description="Move inside the user folders; never overwrites"),
            ToolSpec(name="files.copy", risk="act", params={"src": "file or folder", "dest": "folder or new path"},
                     description="Copy inside the user folders; never overwrites"),
            ToolSpec(name="files.delete", risk="irreversible", params={"path": "file or folder"},
                     description="Move to the Recycle Bin (never deletes permanently); always asks first"),
            ToolSpec(name="files.undo_last", risk="act",
                     description="Undo the latest move or copy: a move goes back, a copy goes to the Recycle Bin"),
        ]

    # ---------------------------------------------------------- path safety
    @staticmethod
    def _expand(raw: str) -> Path:
        return Path(os.path.expandvars(os.path.expanduser(raw.strip())))

    @staticmethod
    def _destination(src: Path, dest: Path) -> str:
        """Where a move or copy really lands, before the root check. prepare() and _transfer() both use this."""
        return str(dest / src.name if dest.is_dir() else dest)

    def _inside(self, raw: Any) -> Path:
        if not isinstance(raw, str) or not raw.strip():
            raise ToolError("a path is required")
        path = self._expand(raw)
        if not path.is_absolute():
            raise ToolError(f"outside_user_folders: {raw!r} must be a full path")
        resolved = path.resolve()  # follows links and junctions, collapses ".."
        if not any(resolved == r or resolved.is_relative_to(r) for r in self._roots):
            raise ToolError(f"outside_user_folders: {raw!r} is not inside {', '.join(str(r) for r in self._roots)}")
        return resolved

    def prepare(self, tool: str, args: dict[str, Any]) -> Target | None:
        for key in PATH_ARGS.get(tool, ()):
            if key == "folder" and not args.get("folder"):
                continue
            path = self._inside(args.get(key))
            if key in ("src", "path") and tool != "files.search":
                if path in self._roots and tool in ("files.move", "files.delete"):
                    raise ToolError(f"{path} is a top user folder; I won't move or delete it")
                if not path.exists():
                    raise ToolError(f"not found: {path}")
        if tool in ("files.move", "files.copy"):
            src, dest = self._inside(args["src"]), self._inside(args["dest"])
            return Target(paths=(str(src), str(self._expand(self._destination(src, dest)).resolve())))
        if tool == "files.delete":
            return Target(paths=(str(self._inside(args["path"])),))
        if tool == "files.search" and not str(args.get("query", "")).strip():
            raise ToolError("query is required")
        if tool == "files.undo_last":
            op = self._last_op()
            src, dest = self._inside(op["src"]), self._inside(op["dest"])
            if not dest.exists():
                raise ToolError(f"can't undo: {dest} is no longer there")
            if op["op"] == "move":
                if src.exists():
                    raise ToolError(f"can't undo: {src} exists again; I never overwrite")
                return Target(paths=(str(src), str(dest)))
            return Target(caution=f"Undoing the copy sends {dest} to the Recycle Bin.", paths=(str(src), str(dest)))
        return None

    def _last_op(self) -> dict[str, Any]:
        op = self._undo.last_file_op() if self._undo is not None else None
        if op is None:
            raise ToolError("nothing to undo: no move or copy is recorded")
        return op

    # ------------------------------------------------------------------- run
    async def call(self, tool: str, args: dict[str, Any]) -> str:
        if tool == "files.search":
            return self._search(str(args["query"]).strip(), args.get("folder"))
        if tool in ("files.move", "files.copy"):
            return self._transfer(tool, self._inside(args["src"]), self._inside(args["dest"]))
        if tool == "files.delete":
            return self._delete(self._inside(args["path"]))
        if tool == "files.undo_last":
            return self._undo_last()
        raise ToolError(f"unknown files tool {tool}")

    def _search(self, query: str, folder: Any) -> str:
        bases = [self._inside(folder)] if folder else [r for r in self._roots if r.exists()]
        needle = query.casefold()
        found: list[str] = []
        scanned = 0
        for base in bases:
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames[:] = [d for d in dirnames if not d.startswith(".")]
                for name in dirnames + filenames:
                    scanned += 1
                    if needle in name.casefold():
                        found.append(str(Path(dirpath) / name))
                        if len(found) >= self._max_results:
                            return "\n".join(found) + f"\n(first {self._max_results} matches)"
                if scanned >= self._max_scanned:
                    return ("\n".join(found) or "no matches") + f"\n(stopped after {self._max_scanned} items)"
        return "\n".join(found) if found else f"no files matching {query!r}"

    def _transfer(self, tool: str, src: Path, dest: Path) -> str:
        target = self._inside(self._destination(src, dest))
        if target.exists():
            raise ToolError(f"{target} already exists; I never overwrite")
        if not target.parent.exists():
            raise ToolError(f"folder {target.parent} doesn't exist")
        if tool == "files.move":
            shutil.move(str(src), str(target))
            ok = target.exists() and not src.exists()
        else:
            if src.is_dir():
                shutil.copytree(src, target)
            else:
                shutil.copy2(src, target)
            ok = target.exists() and src.exists()
        verb = "moved" if tool == "files.move" else "copied"
        if ok and self._undo is not None:
            self._undo.add_file_op("move" if tool == "files.move" else "copy", str(src), str(target),
                                  self._undo_keep)
        return f"{verb} {src} -> {target}" + ("" if ok else " (NOT verified)")

    def _undo_last(self) -> str:
        op = self._last_op()
        assert self._undo is not None  # _last_op checked it
        src, dest = self._inside(op["src"]), self._inside(op["dest"])
        if op["op"] == "move":
            if src.exists():
                raise ToolError(f"can't undo: {src} exists again; I never overwrite")
            if not src.parent.exists():
                raise ToolError(f"can't undo: folder {src.parent} is gone")
            shutil.move(str(dest), str(src))
            if not (src.exists() and not dest.exists()):
                return f"tried to move {dest} back to {src} (NOT verified)"
            self._undo.mark_file_op_undone(op["id"])
            return f"undid the move: {dest} -> {src}"
        self._recycle(dest)
        if dest.exists():
            raise ToolError(f"{dest} is still there; the Recycle Bin move didn't happen")
        self._undo.mark_file_op_undone(op["id"])
        return f"undid the copy: moved {dest} to the Recycle Bin (the original {src} is untouched)"

    def _delete(self, path: Path) -> str:
        self._recycle(path)
        if path.exists():
            raise ToolError(f"{path} is still there; the Recycle Bin move didn't happen")
        return f"moved {path} to the Recycle Bin (restore it from there if needed)"
