"""Undo for move and copy."""

from __future__ import annotations

from pathlib import Path
import pytest
from agent.connectors.base import Catalogue, ToolError
from agent.connectors.files import FilesConnector
from agent.core.executor import Executor
from agent.core.rate_limit import RateLimiter
from agent.records import Records
from tests.fakes import FakeApprover


@pytest.fixture
def docs(tmp_path: Path) -> Path:
    d = tmp_path / "Documents"
    d.mkdir()
    for name in ("page.html", "page.HTM", "x.xhtml", "logo.svg", "macro.docm", "sheet.xlsm", "deck.pptm",
                 "tmpl.dotm", "report.pdf", "notes.txt", "letter.docx"):
        (d / name).write_text("x", encoding="utf-8")
    return d


@pytest.fixture
def db_file():
    return Records()


class Bin:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        folder.mkdir(exist_ok=True)

    def recycle(self, path: Path) -> None:
        path.rename(self.folder / path.name)


@pytest.fixture
def bin_(tmp_path: Path) -> Bin:
    return Bin(tmp_path / "RecycleBin")


@pytest.fixture
def files(docs, bin_, db_file) -> FilesConnector:
    return FilesConnector([docs], recycle=bin_.recycle, undo_log=db_file)


@pytest.fixture
def fex(files, policy, activity, kill_switch, config):
    cat = Catalogue()
    cat.register(files)

    def make(answer: str = "rejected", rate: RateLimiter | None = None) -> Executor:
        return Executor(catalogue=cat, policy=policy, approver=FakeApprover(answer), activity=activity,
                        kill_switch=kill_switch, redact_kinds=config.permissions.redact, approval_timeout_s=1,
                        rate_limiter=rate)
    return make


# ------------------------------------------------------------ undo for move / copy
async def test_undo_a_move(fex, docs, task_factory, db_file) -> None:
    (docs / "Sorted").mkdir()
    ex = fex()
    await ex.run("files.move", {"src": str(docs / "report.pdf"), "dest": str(docs / "Sorted")}, task_factory(), "m")
    assert (docs / "Sorted" / "report.pdf").exists()
    op = db_file.last_file_op()
    assert (op["op"], op["src"], op["dest"]) == ("move", str(docs / "report.pdf"), str(docs / "Sorted" / "report.pdf"))
    step = await ex.run("files.undo_last", {}, task_factory(), "undo")
    assert step.decision.verdict == "allow" and "undid the move" in step.observation
    assert (docs / "report.pdf").exists() and not (docs / "Sorted" / "report.pdf").exists()
    assert db_file.last_file_op() is None


async def test_undo_a_copy_asks_and_uses_the_recycle_bin(fex, docs, bin_, task_factory) -> None:
    (docs / "Copies").mkdir()
    await fex().run("files.copy", {"src": str(docs / "notes.txt"), "dest": str(docs / "Copies")}, task_factory(), "c")
    step = await fex("rejected").run("files.undo_last", {}, task_factory(), "undo")
    assert (step.decision.verdict, step.decision.rule) == ("ask", "caution")
    assert (docs / "Copies" / "notes.txt").exists()
    step = await fex("approved").run("files.undo_last", {}, task_factory(), "undo")
    assert "Recycle Bin" in step.observation
    assert (bin_.folder / "notes.txt").exists() and (docs / "notes.txt").exists()


async def test_undo_never_overwrites(fex, docs, task_factory) -> None:
    (docs / "Sorted").mkdir()
    await fex().run("files.move", {"src": str(docs / "report.pdf"), "dest": str(docs / "Sorted")}, task_factory(), "m")
    (docs / "report.pdf").write_text("a new file with the old name", encoding="utf-8")
    step = await fex().run("files.undo_last", {}, task_factory(), "undo")
    assert step.decision.verdict == "deny" and "never overwrite" in step.observation
    assert (docs / "report.pdf").read_text(encoding="utf-8") == "a new file with the old name"


async def test_nothing_to_undo(files) -> None:
    with pytest.raises(ToolError, match="nothing to undo"):
        files.prepare("files.undo_last", {})
