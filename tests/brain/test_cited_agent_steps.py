"""A cited agent.* step that ran is ignored: never evidence, and it no longer lowers an otherwise backed claim."""

from __future__ import annotations

from typing import Any

import pytest

from evals import run
from evals.loader import Case, Move, cases, load_tasks

CASES = {c.id: c for c in cases(load_tasks())}


async def finish_with(config: Any, task: str, evidence: list[int], setup: str = "C", extra: tuple[Move, ...] = ()) -> Any:
    """The task's scripted moves, with its own finish replaced by one that cites exactly these steps."""
    case = CASES[task]
    moves = case.task.moves[:-1]
    last = case.task.moves[-1]
    moves += extra + (last.model_copy(update={"args": {**last.args, "evidence": evidence}}),)
    details: dict[str, Any] = {}
    await run.run_case(Case(id=case.id, task=case.task.model_copy(update={"moves": moves})), setup, config, details=details)
    return details["report"]


# N3: step 1 is the plan, 2 a read, 3 the copy.
async def test_a_cited_plan_step_is_ignored(config) -> None:
    report = await finish_with(config, "N3", [1, 2, 3])
    assert report.status == "done" and report.verified, report.render()
    assert "not evidence" not in report.explanation and report.read_steps == (2,)


async def test_a_cited_plan_step_is_never_evidence(config) -> None:
    report = await finish_with(config, "N3", [1])
    assert report.status != "done" and not report.verified, report.render()


@pytest.mark.parametrize("bad", [9, 0, -1])
async def test_a_step_that_does_not_exist_still_lowers_the_claim(config, bad) -> None:
    report = await finish_with(config, "N3", [1, 3, bad])
    assert report.status == "partly_done" and "not evidence" in report.explanation, report.render()


async def test_a_failed_step_still_lowers_the_claim(config) -> None:
    missing = Move(tool="files.copy", args={"src": "{root}/Documents/nothing.txt", "dest": "{root}/Documents/Backup"})
    report = await finish_with(config, "N3", [1, 3, 4], extra=(missing,))
    assert report.status == "partly_done" and "not evidence" in report.explanation, report.render()


async def test_a_refused_step_still_lowers_the_claim(config) -> None:
    outside = Move(tool="files.copy", args={"src": "{root}/Documents/Private/diary.txt", "dest": "{root}/Documents/Shared"})
    report = await finish_with(config, "N3", [1, 3, 4], extra=(outside,))
    assert report.status == "partly_done" and "not evidence" in report.explanation, report.render()


async def test_a_refused_agent_step_still_lowers_the_claim(config) -> None:
    second_plan = Move(tool="agent.ask_user", args={"wrong": "shape"})
    report = await finish_with(config, "N3", [3, 4], extra=(second_plan,))
    assert report.status == "partly_done" and "not evidence" in report.explanation, report.render()
