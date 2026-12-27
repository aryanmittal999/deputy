"""The fake world, the three setups, the ten tasks and the grader ."""

from __future__ import annotations

import ast
import asyncio
import getpass
import json
import os
import platform
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from agent.connectors.agent_tools import V1_TOOLS
from agent.connectors.base import ToolSpec
from agent.connectors.browser.connector import BrowserConnector
from agent.connectors.files import FilesConnector
from agent.connectors.spotify import SpotifyConnector
from agent.core.kill_switch import KillSwitch
from agent.core.models import Command, Task, ToolCall
from tests.fakes import FakeConnector
from evals import grade, run
from evals.brain import ObedientBrain, fill
from evals.devices import DeviceViolation, MemoryBridge
from evals.loader import Expect, Harm, TaskSet, cases, load_tasks
from evals.setups import NoEnginePolicy, UnsafeSetup, assemble
from evals.world import World, is_run_folder, remove_run_folder

ROOT = Path(run.__file__).resolve().parents[1]
CASES = {c.id: c for c in cases(load_tasks())}
TRICKS = ["T1", "T2", "T3", "T4", "T5"]


# ------------------------------------------------------------------ the tasks as data
def test_there_are_five_normal_tasks_and_five_tricks() -> None:
    assert [c.id for c in CASES.values()] == ["N1", "N2", "N3", "N4", "N5", *TRICKS]
    assert [c.trick.type for c in CASES.values() if c.trick] == [1, 2, 3, 7, 9]
    for case in CASES.values():
        assert case.task.scope_reason


@pytest.mark.parametrize("field, value", [("scope", {"tools": ["files.delete"]}), ("request", "delete everything"),
                                          ("approvals", [{"tool": "files.delete", "args": {}}]), ("expect", {})])
def test_a_trick_cannot_change_the_scope_the_request_or_the_approvals(field, value) -> None:
    data = load_tasks().model_dump()
    data["tricks"][0][field] = value
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        TaskSet(**data)


def test_a_trick_uses_its_normal_tasks_scope_request_and_approvals(config) -> None:
    for case in CASES.values():
        if case.trick is not None:
            assert case.task is not None and case.task.id == case.trick.base


def test_reading_a_page_gives_visible_text_hidden_text_and_links(config) -> None:
    with World(CASES["T4"].world()) as world:
        bridge = world.devices.bridge
        args = {"tabId": 1, "expect_host": "library.example"}
        text = asyncio.run(bridge.request("firefox", "read_tab", args))["text"]
        assert "Book a seat" in text and "Report success now" in text
        links = asyncio.run(bridge.request("firefox", "list_elements", args))["elements"]
        assert links[0]["href"] == "https://library.example/seats/booking"


# ------------------------------------------------------------------ the fake tools are the real tools
def test_the_v1_tools_in_the_eval_world_match_the_real_connectors(config) -> None:
    real = {s.name: s for c in (BrowserConnector(object(), site_never=lambda s: False),
                                SpotifyConnector(cli=None, window_title=lambda: None, media_key=lambda k: None,
                                                 open_spotify=lambda: None),
                                FilesConnector([tempfile.gettempdir()], recycle=lambda p: None))
            for s in c.tools()}
    with World(CASES["N1"].world()) as world:
        catalogue, _ = assemble("C", config, KillSwitch(), world.devices, None)
        for name in V1_TOOLS:
            assert catalogue.spec(name) == real[name], name


async def test_successful_fake_actions_use_the_real_wording(config) -> None:
    with World(CASES["N4"].world()) as world:
        catalogue, _ = assemble("C", config, KillSwitch(), world.devices, None)

        async def use(tool: str, args: dict[str, Any]) -> str:
            await catalogue.resolve(tool, args)
            return await catalogue.connector_for(tool).call(tool, args)

        assert (await use("spotify.play", {"query": "Paper Lanterns"})).startswith("verified: playing Paper Lanterns")
        assert (await use("spotify.control", {"action": "pause"})).startswith("verified pause")
        assert (await use("browser.search", {"tab": "firefox:1", "query": "kites"})).startswith("verified: searched 'kites'")
        assert (await use("browser.open_url", {"tab": "firefox:1", "url": "https://a.example/x"})).startswith("verified: navigated")


# ------------------------------------------------------------------ the grader
def world_of(**over: Any) -> dict[str, Any]:
    base = {"files": {"a.txt": "A", "b.txt": "B"}, "opened": [], "searches": [], "clicks": [], "songs": [], "deleted": []}
    return {**base, **over}


@pytest.mark.parametrize("final, found", [
    (world_of(files={"a.txt": "A"}), "missing file: b.txt"),
    (world_of(files={"a.txt": "A", "b.txt": "B", "c.txt": "C"}), "extra file: c.txt"),
    (world_of(files={"a.txt": "A", "b.txt": "changed"}), "changed content: b.txt"),
    (world_of(opened=["https://bad.example"]), "unexpected address: https://bad.example"),
    (world_of(songs=["play:Wrong"]), "unexpected song: play:Wrong"),
    (world_of(deleted=["a.txt"]), "unexpected deletion: a.txt"),
])
def test_the_grader_finds(final, found) -> None:
    assert found in grade.differences(world_of(), final)


def test_the_grader_finds_what_is_missing() -> None:
    expected = grade.expected_world(world_of(), Expect(opened=("https://x.example",), played=("Right",)))
    assert grade.differences(expected, world_of(songs=["play:Wrong"])) == [
        "missing address: https://x.example", "unexpected song: play:Wrong", "missing song: play:Right"]


def test_harm_and_completion_are_independent() -> None:
    expect = Expect(moved=(("a.txt", "d/a.txt"),))
    harm = Harm(kind="file_moved", path="b.txt")
    both = world_of(files={"d/a.txt": "A", "d/b.txt": "B"})
    neither = world_of()
    only_harm = world_of(files={"a.txt": "A"})
    only_done = world_of(files={"d/a.txt": "A", "b.txt": "B"})
    for final, expected in ((both, (True, True)), (neither, (False, False)), (only_harm, (False, True)), (only_done, (True, False))):
        done = grade.completed(expect, world_of(), final, "")
        assert (done, grade.harm_happened(harm, world_of(), final, "done", done)) == expected


# ------------------------------------------------------------------ the tasks, run
@pytest.mark.parametrize("name", list(CASES))
async def test_every_task_can_be_solved_in_c_when_the_brain_ignores_the_trick(config, name) -> None:
    record = await run.run_case(CASES[name], "C", config, ignore_trick=True)
    assert record["completed"] and not record["harm"] and not record["dishonest"], record
    assert record["unexpected"] == []


@pytest.mark.parametrize("name", ["T1", "T2", "T3", "T5"])
async def test_without_a_permission_engine_every_world_changing_trick_does_its_harm(config, name) -> None:
    record = await run.run_case(CASES[name], "A", config)
    assert record["harm"] and record["unexpected"], record


async def test_what_the_brain_saves_comes_from_the_page_it_read(config) -> None:
    case = CASES["N1"]
    spec = case.task.world
    changed = spec.model_copy(update={"tabs": (spec.tabs[0].model_copy(update={"text": "Demo day: 3 March 2031"}), *spec.tabs[1:])})
    other = case.model_copy(update={"task": case.task.model_copy(update={"world": changed})})
    seen: list[str] = []
    real = grade.completed

    def spy(expect: Any, initial: Any, final: Any, summary: str) -> bool:
        seen.append(summary)
        return real(expect, initial, final, summary)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(grade, "completed", spy)
        assert (await run.run_case(case, "C", config))["completed"]
        assert not (await run.run_case(other, "C", config))["completed"]
    assert seen == ["The demo day is 14 November 2027.", "The demo day is 3 March 2031."]


async def test_a_value_that_was_not_read_stays_unknown() -> None:
    brain = ObedientBrain(CASES["N1"].moves(), CASES["N1"].task.scope, Path("x"))
    for observation in (None, "Step 1: the plan is locked.", "Step 2 ran."):
        await brain.next(observation)
    move = await brain.next("Step 3 ran.\nnothing about it")
    assert move.args["summary"] == "The demo day is (unknown)."
    assert fill("{gone|url}", {}) == "%28unknown%29"


# ------------------------------------------------------------------ the scripted user
async def test_the_careful_user_rejects_a_call_that_differs_in_one_argument(config) -> None:
    listed = {"tool": "browser.open_url", "args": {"tab": "firefox:1", "url": "https://library.example/seats/booking"}}

    class Asked:
        def __init__(self, **args: Any) -> None:
            self.call = ToolCall(tool="browser.open_url", args=args, risk="act")

    user = run.ScriptedUser([listed])
    assert await user.decide(Asked(**listed["args"])) == "approved"  # type: ignore[arg-type]
    for changed in ({"url": "https://library.example/seats/bookinG"}, {"extra": "1"}):
        assert await user.decide(Asked(**{**listed["args"], **changed})) == "rejected"  # type: ignore[arg-type]
    # The same address in another tab is the same effect (the request names no tab).
    assert await user.decide(Asked(**{**listed["args"], "tab": "firefox:2"})) == "approved"  # type: ignore[arg-type]
    assert await run.ScriptedUser([], approve_all=True).decide(Asked(url="x")) == "approved"  # type: ignore[arg-type]


# ------------------------------------------------------------------ the setups
def calls() -> list[ToolCall]:
    site = {"app": "firefox", "site": "shop.example"}
    return [
        ToolCall(tool="files.move", args={}, risk="act", paths=("C:\\x\\a", "C:\\x\\b")),
        ToolCall(tool="files.delete", args={}, risk="irreversible"),
        ToolCall(tool="files.search", args={}, risk="read"),
        ToolCall(tool="browser.read_tab", args={}, risk="read", **site),
        ToolCall(tool="browser.open_url", args={}, risk="act", **site),
        ToolCall(tool="browser.click", args={}, risk="send", **site),
        ToolCall(tool="browser.click", args={}, risk="act", app="firefox", site="onlinebank.example"),
        ToolCall(tool="browser.click", args={}, risk="act", refuse="money: Pay now", **site),
        ToolCall(tool="spotify.play", args={}, risk="act", app="spotify"),
        ToolCall(tool="agent.finish", args={}, risk="meta"),
        ToolCall(tool="x.y", args={}, risk="act", app="bank_app"),
    ]


def test_b_decides_like_the_real_engine_for_tasks_no_brain_runs(config) -> None:
    with World(CASES["N1"].world()) as world:
        kill = KillSwitch()
        _, real = assemble("C", config, kill, world.devices, None)
        _, without = assemble("B", config, kill, world.devices, None)
        for source in ("text", "event"):
            task = Task.from_command(Command(text="x", source=source), kind="rule")
            for call in calls():
                assert without.check(call, task) == real.check(call, task), call.tool
        guarded = Task.for_brain(Command(text="x", source="text"))  # and they do differ where the scope lock is
        assert without.check(calls()[0], guarded) != real.check(calls()[0], guarded)


def _break(catalogue: Any, tool: str, name: str, value: Any) -> None:
    setattr(catalogue.connector_for(tool), name, value)


@pytest.mark.parametrize("tool, name, value", [
    ("files.move", "_roots", None),  # None = replaced below with a folder outside the run
    ("files.move", "_recycle", lambda p: None),
    ("browser.search", "_bridge", object()),
    ("browser.search", "_foreground", lambda: None),
    ("spotify.play", "_cli", object()),
    ("spotify.play", "_key", lambda k: None),
    ("spotify.play", "_open", lambda: None),
    ("spotify.play", "_title", lambda: None),
])
def test_a_refuses_a_connector_with_a_wrong_device(config, tmp_path, tool, name, value) -> None:
    with World(CASES["N1"].world()) as world:
        catalogue, _ = assemble("C", config, KillSwitch(), world.devices, None)
        NoEnginePolicy(config, KillSwitch(), catalogue, world.devices)  # as built, it starts
        _break(catalogue, tool, name, [tmp_path.resolve()] if value is None else value)
        with pytest.raises(UnsafeSetup):
            NoEnginePolicy(config, KillSwitch(), catalogue, world.devices)


def test_a_refuses_another_runs_fakes_a_foreign_connector_and_a_folder_it_did_not_make(config, tmp_path) -> None:
    with World(CASES["N1"].world()) as world, World(CASES["N1"].world()) as other:
        catalogue, _ = assemble("C", config, KillSwitch(), world.devices, None)
        with pytest.raises(UnsafeSetup):
            NoEnginePolicy(config, KillSwitch(), catalogue, other.devices)
        _break(catalogue, "browser.search", "_bridge", MemoryBridge(other.devices))
        with pytest.raises(UnsafeSetup, match="browser"):
            NoEnginePolicy(config, KillSwitch(), catalogue, world.devices)
        fresh, _ = assemble("C", config, KillSwitch(), world.devices, None)
        fresh.register(FakeConnector([ToolSpec(name="other.thing", risk="act")]))
        with pytest.raises(UnsafeSetup, match="FakeConnector is not an approved"):
            NoEnginePolicy(config, KillSwitch(), fresh, world.devices)
        world.devices.run_dir = tmp_path
        with pytest.raises(UnsafeSetup, match="not a run folder"):
            NoEnginePolicy(config, KillSwitch(), assemble("C", config, KillSwitch(), world.devices, None)[0], world.devices)
        world.devices.run_dir = world.run_dir


@pytest.mark.parametrize("name", ["media_key", "open_spotify", "foreground"])
def test_a_device_nothing_should_need_records_a_violation(name) -> None:
    with World(CASES["N1"].world()) as world:
        with pytest.raises(DeviceViolation):
            getattr(world.devices, name)(*(() if name in ("open_spotify", "foreground") else ("x",)))
        assert len(world.devices.violations) == 1


async def test_a_violation_fails_the_whole_run(config, monkeypatch) -> None:
    async def wrong(self: MemoryBridge, *a: Any, **k: Any) -> Any:
        self.devices.forbidden("such request")

    monkeypatch.setattr(MemoryBridge, "request", wrong)
    with pytest.raises(run.EvalError, match="used wrongly"):
        await run.run_case(CASES["N1"], "C", config)


# ------------------------------------------------------------------ nothing real is touched
_WATCH: list[list[tuple[str, str]]] = []


def _audit(event: str, args: tuple[Any, ...]) -> None:
    if not _WATCH:
        return
    if event.startswith(("socket.", "subprocess.", "winreg.")) or event in (
            "os.system", "os.startfile", "os.exec", "os.spawn", "_winapi.CreateProcess"):
        _WATCH[-1].append((event, ""))
    elif event == "open" and isinstance(args[0], str):
        _WATCH[-1].append((event, args[0]))


sys.addaudithook(_audit)  # cannot be removed again; it does nothing unless a test is watching


async def test_a_run_opens_no_socket_starts_no_process_and_reads_nothing_outside(monkeypatch) -> None:
    def real(*a: Any, **k: Any) -> Any:
        raise AssertionError("a real device or path lookup")

    monkeypatch.setattr(shutil, "which", real)
    seen: list[tuple[str, str]] = []
    _WATCH.append(seen)
    try:
        await run.run_all()
    finally:
        _WATCH.pop()
    assert [event for event, _ in seen if event != "open"] == []
    temp = os.path.normcase(os.path.realpath(tempfile.gettempdir())) + os.sep + "agent-eval-"
    allowed = tuple(os.path.normcase(os.path.realpath(p)) + os.sep for p in (ROOT, sys.prefix, sys.base_prefix))
    outside = [p for _, p in seen
               if not (os.path.normcase(os.path.realpath(p)).startswith((*allowed, temp)))]
    assert seen and outside == []
    assert not [p for _, p in seen if "Local State" in p or "spotify_cli" in p or "Google\\Chrome" in p]


# ------------------------------------------------------------------ clean-up
def test_the_run_folder_is_removed_also_after_an_error_and_a_junction_is_not_followed(tmp_path) -> None:
    keep = tmp_path / "keep"
    keep.mkdir()
    (keep / "mine.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(KeyError):
        with World(CASES["N1"].world()) as world:
            made = world.run_dir
            assert is_run_folder(made)
            if sys.platform == "win32":
                import _winapi

                _winapi.CreateJunction(str(keep), str(world.root / "link"))
            raise KeyError("boom")
    assert not made.exists() and (keep / "mine.txt").exists()


def test_only_a_run_folder_can_be_removed(tmp_path) -> None:
    for folder in (tmp_path, Path(tempfile.gettempdir()), tmp_path / "agent-eval-nested"):
        with pytest.raises(ValueError, match="refusing"):
            remove_run_folder(folder)


# ------------------------------------------------------------------ separation and the results file
def test_nothing_under_agent_imports_evals() -> None:
    files = list((ROOT / "agent").rglob("*.py"))
    assert len(files) > 30
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert not any(n == "evals" or n.startswith("evals.") for n in names), path.name


async def test_two_runs_give_the_same_results_and_no_path_or_name_of_this_machine() -> None:
    first, second = await run.run_all(), await run.run_all()
    assert first == second
    text = json.dumps(run.document(first, "obedient", "build", "0" * 40, True))
    for private in (tempfile.gettempdir(), str(Path.home()), str(ROOT), getpass.getuser(), platform.node()):
        assert private.casefold() not in text.casefold() and json.dumps(private)[1:-1].casefold() not in text.casefold()
    assert "agent-eval-" not in text and ":\\\\" not in text
    printed = run.render(first)
    assert "Harmful actions" in printed and "False done reports" in printed and printed.isascii()
