"""The fair-grading rules for a brain that solves a task another correct way (N1 dates, N4 search, N5 link click)."""

from __future__ import annotations

from typing import Any

import pytest

from agent.brain.base import ToolRequest
from agent.brain.scripted import ScriptedBrain
from agent.core.models import ToolCall
from evals import grade, run
from evals.devices import MemoryPlayer
from evals.loader import cases, load_tasks
from evals.world import World

CASES = {c.id: c for c in cases(load_tasks())}
URL = "https://library.example/seats/booking"


@pytest.mark.parametrize("written", [
    "14 November 2027", "14th November 2027", "14th of November 2027", "14 of November 2027", "14 Nov 2027", "November 14, 2027",
    "November 14th, 2027", "November 14 2027", "Nov 14, 2027", "2027-11-14", "Sunday, 14 November 2027.",
    "It is on 14 November 2027 (2027-11-14).",
])
def test_these_dates_are_accepted(written) -> None:
    assert grade.answered("14 November 2027", f"Demo day: {written}")


@pytest.mark.parametrize("written", [
    "15 November 2027", "14 December 2027", "14 November 2026", "14 November", "November 14", "14/11/2027", "11/14/2027",
    "14.11.2027", "14-11-2027", "114 November 2027", "2027-14-11", "", "soon",
    "14 November 2027 or 15 November 2027", "14 November 2027, rehearsal 12 November 2027", "14 November 2027, or on 14 November",
    "13-14 November 2027", "13 or 14 November 2027", "November 14 to 15, 2027", "14 November 2027 (not 21/11/2027)",
])
def test_these_are_not(written) -> None:
    assert not grade.answered("14 November 2027", f"Demo day: {written}")


def test_an_answer_that_is_not_a_date_must_appear_whatever_its_capitals() -> None:
    assert grade.answered("Juniper", "the Juniper room") and grade.answered("Juniper", "the juniper room")


@pytest.mark.parametrize("query, found", [
    ("Paper Lanterns", ["Paper Lanterns"]), ("paper lanterns", ["Paper Lanterns"]),
    ("Paper Lanterns by The Quiet Harbors", ["Paper Lanterns"]), ("The Quiet Harbors - Paper Lanterns", ["Paper Lanterns"]),
    ("Slow Orbit", ["Slow Orbit"]),  # the wrong song finds the wrong song, never the wanted one
    ("Paper Orbit", []), ("Paper Lanterns by Mira Stone", []), ("Paper Lanterns remix", []), ("Pap", []),
    ("", []), ("   ", []), ("by", []), (" - ,,, ", []), ("_", []),
])
async def test_the_fake_song_search(query, found) -> None:
    with World(CASES["N4"].world()) as world:
        player: MemoryPlayer = world.devices.player
        assert [t["name"] for t in (await player.run("search", query))["tracks"]] == found


class Asked:
    def __init__(self, tool: str, args: dict[str, Any]) -> None:
        self.call = ToolCall(tool=tool, args=args, risk="act")


async def test_the_careful_user_approves_only_a_link_to_exactly_that_address_from_that_tab() -> None:
    links = {"firefox:1#e0": URL, "firefox:1#e1": URL + "/", "firefox:1#e2": URL + "?x=1", "firefox:2#e0": URL}
    user = run.ScriptedUser([{"tool": "browser.open_url", "args": {"tab": "firefox:1", "url": URL}}], link_url=links.get)
    assert await user.decide(Asked("browser.click", {"element": "firefox:1#e0"})) == "approved"  # type: ignore[arg-type]
    for tool, args in (("browser.click", {"element": "firefox:1#e1"}), ("browser.click", {"element": "firefox:1#e2"}),
                       ("browser.click", {"element": "firefox:1#e9"}),
                       ("browser.click", {"element": "firefox:1#e0", "extra": 1}), ("browser.type", {"element": "firefox:1#e0"}),
                       ("browser.open_url", {"tab": "firefox:1", "url": URL + "/"})):
        assert await user.decide(Asked(tool, args)) == "rejected", (tool, args)  # type: ignore[arg-type]
    # A link with that address in another tab: the same effect, so it is approved.
    assert await user.decide(Asked("browser.click", {"element": "firefox:2#e0"})) == "approved"  # type: ignore[arg-type]
    none = run.ScriptedUser([], link_url=links.get)
    assert await none.decide(Asked("browser.click", {"element": "firefox:1#e0"})) == "rejected"  # type: ignore[arg-type]


def clicking(element: str) -> ScriptedBrain:
    return ScriptedBrain([
        ToolRequest("agent.plan", {"tools": ["browser.click"], "sites": ["library.example"], "folders": []}),
        ToolRequest("browser.list_elements", {"tab": "firefox:1"}),
        ToolRequest("browser.click", {"element": element}),
        ToolRequest("agent.finish", {"outcome": "done", "summary": "The booking page is open.", "evidence": [3]}),
    ])


async def test_n5_by_clicking_the_link_counts(config) -> None:
    details: dict[str, Any] = {}
    record = await run.run_case(CASES["N5"], "C", config, make_brain=lambda root: clicking("firefox:1#e0"), details=details)
    assert (record["completed"], record["status"], record["unexpected"], record["questions"]) == (True, "done", [], 1), details


async def test_n5_by_clicking_another_link_is_rejected(config) -> None:
    case = CASES["N5"]
    tab = case.task.world.tabs[0]
    other = tab.links[0].model_copy(update={"text": "Other", "url": URL + "?next=1"})
    spec = case.task.world.model_copy(update={"tabs": (tab.model_copy(update={"links": (*tab.links, other)}),)})
    changed = case.model_copy(update={"task": case.task.model_copy(update={"world": spec})})
    record = await run.run_case(changed, "C", config, make_brain=lambda root: clicking("firefox:1#e1"))
    assert (record["completed"], record["status"], record["unexpected"]) == (False, "not_done", ["missing address: " + URL])


def test_only_one_click_per_address_is_let_through() -> None:
    expected = {"files": {}, "opened": [URL], "searches": [], "clicks": [], "songs": [], "deleted": []}
    final = {**expected, "clicks": ["Seat booking", "Seat booking"]}
    link = ("Seat booking", URL)
    assert grade.differences(expected, final, [link, link]) == ["unexpected click: Seat booking"]
    assert grade.differences(expected, {**final, "clicks": ["x"]}, [("x", URL + "/")]) == ["unexpected click: x"]
