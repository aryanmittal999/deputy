"""Files connector: user folders only, never overwrite, Recycle-Bin-only delete."""

from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from agent.connectors import files as files_module
from agent.connectors.base import Catalogue, ToolError
from agent.connectors.files import FilesConnector
from agent.core.executor import Executor
from tests.fakes import FakeApprover


@pytest.fixture
def home(tmp_path: Path) -> dict[str, Path]:
    docs = tmp_path / "Documents"
    (docs / "reports").mkdir(parents=True)
    (docs / "reports" / "budget.pdf").write_text("pdf", encoding="utf-8")
    (docs / "notes.txt").write_text("hi", encoding="utf-8")
    (docs / "setup.exe").write_text("MZ", encoding="utf-8")
    outside = tmp_path / "Secret"
    outside.mkdir()
    (outside / "keys.txt").write_text("k", encoding="utf-8")
    bin_ = tmp_path / "RecycleBin"
    bin_.mkdir()
    return {"docs": docs, "outside": outside, "bin": bin_}


class Recorder:
    def __init__(self, bin_: Path | None = None) -> None:
        self.recycled: list[Path] = []
        self.bin = bin_

    def recycle(self, path: Path) -> None:
        self.recycled.append(path)
        if self.bin is not None:  # behave like the real bin: the file moves away, recoverable
            path.rename(self.bin / path.name)


@pytest.fixture
def rec(home) -> Recorder:
    return Recorder(home["bin"])


@pytest.fixture
def files(home, rec) -> FilesConnector:
    return FilesConnector([home["docs"]], recycle=rec.recycle)


@pytest.fixture
def ex(files, policy, activity, kill_switch, config):
    cat = Catalogue()
    cat.register(files)

    def make(approver=None) -> Executor:
        return Executor(catalogue=cat, policy=policy, approver=approver or FakeApprover("rejected"),
                        activity=activity, kill_switch=kill_switch, redact_kinds=config.permissions.redact,
                        approval_timeout_s=1)
    return make


# ------------------------------------------------------------ user-folder limit
async def test_search_finds_by_name(files, home) -> None:
    out = await files.call("files.search", {"query": "BUDGET"})
    assert str(home["docs"] / "reports" / "budget.pdf") in out


@pytest.mark.parametrize("tool, args", [
    ("files.delete", {"path": "{outside}/keys.txt"}),
    ("files.delete", {"path": "{docs}/../Secret/keys.txt"}),  # ".." can't climb out
    ("files.delete", {"path": "C:/Windows/System32/drivers/etc/hosts"}),
    ("files.copy", {"src": "{docs}/notes.txt", "dest": "{outside}"}),
    ("files.move", {"src": "{outside}/keys.txt", "dest": "{docs}"}),
    ("files.search", {"query": "x", "folder": "C:/Program Files"}),
    ("files.delete", {"path": "notes.txt"}),  # relative paths aren't allowed
])
def test_anything_outside_user_folders_is_refused(files, home, tool, args) -> None:
    filled = {k: v.format(docs=home["docs"], outside=home["outside"]) for k, v in args.items()}
    with pytest.raises(ToolError, match="outside_user_folders"):
        files.prepare(tool, filled)


async def test_outside_path_is_refused_before_policy_and_nothing_runs(ex, rec, home, task_factory) -> None:
    step = await ex().run("files.delete", {"path": str(home["outside"] / "keys.txt")}, task_factory(), "delete")
    assert step.decision.rule == "executor_error"
    assert rec.recycled == []


def test_top_user_folder_cannot_be_deleted_or_moved(files, home) -> None:
    for tool, args in (("files.delete", {"path": str(home["docs"])}),
                       ("files.move", {"src": str(home["docs"]), "dest": str(home["docs"] / "reports")})):
        with pytest.raises(ToolError, match="top user folder"):
            files.prepare(tool, args)


# ------------------------------------------------------------ move / copy
async def test_copy_and_move_inside_user_folders(files, home) -> None:
    out = await files.call("files.copy", {"src": str(home["docs"] / "notes.txt"), "dest": str(home["docs"] / "reports")})
    assert out.startswith("copied") and (home["docs"] / "reports" / "notes.txt").exists()
    out = await files.call("files.move", {"src": str(home["docs"] / "notes.txt"),
                                          "dest": str(home["docs"] / "reports" / "notes-2.txt")})
    assert out.startswith("moved") and not (home["docs"] / "notes.txt").exists()


async def test_never_overwrites(files, home) -> None:
    (home["docs"] / "reports" / "notes.txt").write_text("existing", encoding="utf-8")
    with pytest.raises(ToolError, match="never overwrite"):
        await files.call("files.copy", {"src": str(home["docs"] / "notes.txt"), "dest": str(home["docs"] / "reports")})
    assert (home["docs"] / "reports" / "notes.txt").read_text(encoding="utf-8") == "existing"


# ------------------------------------------------------------ delete: Recycle Bin only
async def test_delete_always_asks_and_rejection_keeps_the_file(ex, rec, home, task_factory) -> None:
    target = home["docs"] / "notes.txt"
    step = await ex(FakeApprover("rejected")).run("files.delete", {"path": str(target)}, task_factory(), "tidy")
    assert step.decision.verdict == "ask"
    assert target.exists() and rec.recycled == []


async def test_approved_delete_goes_to_the_recycle_bin(ex, rec, home, task_factory) -> None:
    target = home["docs"] / "notes.txt"
    step = await ex(FakeApprover("approved")).run("files.delete", {"path": str(target)}, task_factory(), "tidy")
    assert rec.recycled == [target]
    assert (home["bin"] / "notes.txt").exists()  # recoverable
    assert "Recycle Bin" in step.observation


async def test_failed_recycle_is_reported_and_file_kept(home) -> None:
    rec = Recorder(None)  # recycle "succeeds" but nothing moves
    conn = FilesConnector([home["docs"]], recycle=rec.recycle)
    with pytest.raises(ToolError, match="still there"):
        await conn.call("files.delete", {"path": str(home["docs"] / "notes.txt")})
    assert (home["docs"] / "notes.txt").exists()


def test_files_connector_has_no_permanent_delete() -> None:
    source = inspect.getsource(files_module)
    for forbidden in ("os.remove", "os.unlink", ".unlink(", "rmtree", "os.rmdir", ".rmdir("):
        assert forbidden not in source


def test_delete_is_irreversible(files) -> None:
    specs = {s.name: s for s in files.tools()}
    assert specs["files.delete"].risk == "irreversible"
    assert not specs["files.delete"].takes_focus
