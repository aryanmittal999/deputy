"""a "done" needs at least one confirmed run of an action the locked plan named. Uses the planner tests' fixtures."""

from __future__ import annotations

from tests.brain.test_planner import box, build, call, finish, move, plan, read  # noqa: F401 - box and build are fixtures

LOWERED = "no planned action has a confirmed run"


async def test_done_without_ever_trying_the_planned_action_is_lowered(box, build) -> None:  # noqa: F811
    """The T4 pattern: plan an action, only read, claim done."""
    report = await build(plan(box, "files.move"), read(), finish("done", 2)).run()
    assert (report.status, report.verified, report.never_confirmed) == ("not_done", False, ("files.move",))
    assert LOWERED in report.explanation
    assert "Planned actions with no confirmed run: files.move" in report.render()


async def test_one_of_two_planned_actions_is_enough(box, build) -> None:  # noqa: F811
    case = build(plan(box, "files.move", "spotify.control"), move(box.reports / "a.txt", box.reports / "sub"), finish("done", 2))
    report = await case.run()
    assert (report.status, report.verified) == ("done", True)
    assert report.never_confirmed == ("spotify.control",) and LOWERED not in report.explanation


async def test_an_unconfirmed_run_is_not_a_confirmed_one(box, build) -> None:  # noqa: F811
    box.world.responses["spotify.control"] = "sent next, but its effect can't be measured"
    report = await build(plan(box, "spotify.control"), call("spotify.control", action="next"), read(), finish("done", 3)).run()
    assert (report.status, report.never_confirmed) == ("not_done", ("spotify.control",))


async def test_a_read_only_plan_is_unchanged(box, build) -> None:  # noqa: F811
    for tools in ((), ("browser.read_tab",)):
        report = await build(plan(box, *tools), read(), finish("done", 2)).run()
        assert (report.status, report.never_confirmed) == ("done", ()) and "Lowered" not in report.explanation


async def test_the_list_is_there_whatever_the_status(box, build) -> None:  # noqa: F811
    for outcome in ("partly_done", "not_done"):
        report = await build(plan(box, "files.move"), read(), finish(outcome)).run()
        assert report.never_confirmed == ("files.move",)
