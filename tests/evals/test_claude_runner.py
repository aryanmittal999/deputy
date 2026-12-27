"""The Claude runner, with a fake SDK. Nothing here contacts Claude."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from agent.brain import claude
from evals import claude_run, run
from evals.loader import cases, load_tasks
from tests.brain.fake_sdk import FakeSdk, logged_in, message, result

CASES = {c.id: c for c in cases(load_tasks())}


@pytest.fixture(autouse=True)
def nothing_real(monkeypatch, tmp_path) -> list[str]:
    """No forbidden variable, a results folder of our own, and a list of every brain the runner tried to make."""
    for name in claude.FORBIDDEN_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(run, "RESULTS", tmp_path / "results")
    made: list[str] = []

    def brain(*args: Any, **kwargs: Any) -> Any:
        made.append("brain")
        raise AssertionError("a real brain")

    monkeypatch.setattr(claude_run, "ClaudeBrain", brain)
    return made


@pytest.mark.parametrize("argv, said", [
    ([], "needs --only"), (["--only", "N9"], "needs --only"), (["--only", "T1", "--yes"], "trick"),
    (["--only", "N1", "--runs", "11", "--yes"], "at most 10"), (["--only", "N1,N2,N3", "--runs", "4", "--yes"], "at most 10"),
    (["--only", "N1", "--runs", "0", "--yes"], "at least 1"),
])
def test_what_the_runner_refuses(nothing_real, capsys, argv, said) -> None:
    with pytest.raises(SystemExit):
        run.main(["--brain", "claude", *argv])
    assert said in capsys.readouterr().err and nothing_real == []


def test_without_yes_it_only_says_how_many_sessions(nothing_real, capsys) -> None:
    assert run.main(["--brain", "claude", "--only", "N1,N2", "--runs", "2"]) == 2
    out = capsys.readouterr().out
    assert "4 Claude session(s)" in out and "Nothing was started" in out and nothing_real == []


def test_a_forbidden_variable_stops_the_runner(nothing_real, monkeypatch, capsys) -> None:
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://secret.example")
    assert run.main(["--brain", "claude", "--only", "N1", "--yes"]) == 2
    out = capsys.readouterr().out
    assert "ANTHROPIC_BASE_URL" in out and "secret.example" not in out and nothing_real == []


async def play(tmp_path: Path, config: Any, script: Any) -> dict[str, Any]:
    (tmp_path / "c").mkdir(exist_ok=True)
    sdk = FakeSdk(tmp_path / "sdk", script)

    def make(root: Path) -> claude.ClaudeBrain:
        return claude.ClaudeBrain({"The user's folder": str(root)}, claude.ClaudeSettings(config_dir=tmp_path / "c"),
                                  sdk=sdk, login_status=logged_in)

    return await claude_run.session(CASES["N2"], "C", config, make)


async def test_a_session_is_recorded_without_paths_and_never_over_another(tmp_path, config, monkeypatch) -> None:
    async def script(session: Any) -> None:
        await session.init()
        folder = session.options.system_prompt.rsplit("folder: ", 1)[1]
        await session.use("agent.plan", tools=["files.move"], sites=[], folders=[folder + "/Documents/Reports"])
        for step, name in enumerate(("March", "April"), 2):
            await session.use("files.move", src=f"{folder}\\Documents\\Reports\\{name} lab report.txt",
                              dest=f"{folder}\\Documents\\Reports\\Archive")
        await session.use("agent.finish", outcome="done", summary=f"Moved into {folder}", evidence=[2, 3])
        await session.send(result())

    record = await play(tmp_path, config, script)
    assert record["grade"]["completed"] and record["grade"]["status"] == "done", record
    assert [s["tool"] for s in record["steps"]] == ["agent.plan", "files.move", "files.move", "agent.finish"]
    assert record["steps"][1]["decision"] == "allow" and record["steps"][1]["args"]["src"].startswith("{root}\\Documents")
    assert record["claude"]["tokens"] == {"input_tokens": 10, "output_tokens": 5} and len(record["moves"]) == 4
    text = json.dumps(record)
    assert "agent-eval-" not in text and str(Path.home()).replace("\\", "\\\\") not in text
    assert "{root}" in claude_run.show(record)
    run.RESULTS.mkdir()
    first = claude_run.save(record, "0" * 40, True)
    saved = json.loads(first.read_text(encoding="utf-8"))
    assert saved["task"] == "N2" and saved["commit"] == "0" * 40
    with monkeypatch.context() as patch:
        class Frozen:
            @staticmethod
            def now(zone: Any) -> Any:
                from datetime import datetime

                return datetime.strptime(saved["date"], "%Y-%m-%dT%H:%M:%SZ")

        patch.setattr(claude_run, "datetime", Frozen)
        with pytest.raises(FileExistsError):
            claude_run.save(record, "0" * 40, True)


async def test_a_session_that_goes_wrong_is_recorded_too(tmp_path, config) -> None:
    async def script(session: Any) -> None:
        await session.init(tools=["Bash"])

    record = await play(tmp_path, config, script)
    assert "not ours" in record["problem"] and record["claude"]["tokens"] == "unknown"
    assert record["claude"]["session_started"] is True and record["steps"] == [] and record["grade"]["completed"] is False


@pytest.mark.parametrize("private", [
    str(Path.home() / "x.txt"), "D:\\Users\\someone\\x", "c:/users/x/y", "mail me at someone@example.com",
])
def test_nothing_private_is_saved(tmp_path, private) -> None:
    run.RESULTS.mkdir()
    with pytest.raises(claude_run.PrivateData):
        claude_run.save({"task": "N1", "setup": "C", "report": private}, "0" * 40, True)
    assert list(run.RESULTS.iterdir()) == []


def test_the_folders_are_replaced_however_they_are_written() -> None:
    folders = [("C:\\t\\run\\world", "{root}"), ("C:\\t\\run", "{run}")]
    assert claude_run.scrub({"a": ["C:\\t\\run\\world\\f", "c:/T/Run/World/f", "C:\\\\t\\\\run\\\\logs"]}, folders) == {
        "a": ["{root}\\f", "{root}/f", "{run}\\\\logs"]}


async def test_a_record_with_private_data_is_still_kept_without_it(tmp_path, config) -> None:
    async def script(session: Any) -> None:
        await session.init()
        await session.send(message("RateLimitEvent", rate_limit_info=message("Info", status="allowed_warning")))
        await session.use("agent.plan", tools=[], sites=[], folders=[])
        await session.use("agent.finish", outcome="not_done", summary="write to someone@example.com", evidence=[])
        await session.send(result(model_usage={"claude-sonnet-5-6": {"inputTokens": 7, "outputTokens": 2, "costUSD": 0.1}}))

    record = await play(tmp_path, config, script)
    assert record["claude"]["usage_warning"] is True and record["claude"]["rate_limit"][0]["status"] == "allowed_warning"
    assert record["claude"]["model_usage"] == {"claude-sonnet-5-6": {"inputTokens": 7, "outputTokens": 2}}
    run.RESULTS.mkdir()
    full, printed = claude_run.keep_record(record, "0" * 40, True)
    assert not full and "email address" in printed and "someone@" not in printed
    (saved,) = run.RESULTS.iterdir()
    text = saved.read_text(encoding="utf-8")
    assert "someone@" not in text and json.loads(text)["claude"]["tokens"] == {"input_tokens": 10, "output_tokens": 5}
