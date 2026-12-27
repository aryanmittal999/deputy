"""Executor: one path, fail closed, everything logged, secrets redacted."""

from __future__ import annotations

import pytest

from tests.fakes import FakeApprover

OTP = "482913"
CARD = "4111 1111 1111 1111"


async def test_allow_runs_exactly_once(make_executor, connector, task_factory) -> None:
    step = await make_executor().run("spotify.control", {"action": "next"}, task_factory(), "the user said skip")
    assert connector.calls == [("spotify.control", {"action": "next"})]
    assert step.decision.verdict == "allow"
    assert "ok: spotify.control" in step.observation


async def test_deny_never_calls_connector(make_executor, connector, task_factory) -> None:
    step = await make_executor().run("app.open", {"app": "BANK_APP"}, task_factory(), "open the bank app")
    assert connector.calls == []
    assert (step.decision.verdict, step.decision.rule) == ("deny", "never:bank_app")
    assert step.observation.startswith("refused:")


@pytest.mark.parametrize(
    "approver",
    [
        FakeApprover("rejected"),
        FakeApprover("expired"),
        FakeApprover("edited"),  # an edited draft is asked again, never run as-is
        FakeApprover("pending"),
        FakeApprover("APPROVED"),  # not the exact word -> no
        FakeApprover(True),  # garbage -> no
        FakeApprover(raises=RuntimeError("tray crashed")),
        FakeApprover("approved", delay=5),  # times out -> expired
    ],
    ids=["rejected", "expired", "edited", "pending", "wrong-case", "garbage", "error", "timeout"],
)
async def test_ask_without_clear_approval_never_runs(make_executor, connector, task_factory, approver) -> None:
    step = await make_executor(approver=approver, timeout=0.1).run(
        "chat.send", {"name": "Sam", "text": "hi"}, task_factory(), "reply to Sam"
    )
    assert connector.calls == []
    assert len(approver.calls) == 1
    assert step.decision.verdict == "ask"
    assert step.observation.startswith("not approved")


async def test_ask_with_explicit_approval_runs_once(make_executor, connector, task_factory) -> None:
    approver = FakeApprover("approved")
    step = await make_executor(approver=approver).run(
        "chat.send", {"name": "Sam", "text": "hi"}, task_factory(), "reply to Sam"
    )
    assert len(connector.calls) == 1
    assert step.observation.startswith("approved;")


async def test_approval_rows_are_saved(make_executor, db, task_factory) -> None:
    task = task_factory()
    await make_executor(approver=FakeApprover("rejected")).run(
        "chat.send", {"name": "Sam", "text": "hi"}, task, "reply"
    )
    (row,) = db.approvals_for(task.id)
    assert (row["tool"], row["status"]) == ("chat.send", "rejected")
    assert row["expires_at"] and row["decided_at"]
    assert '"Sam"' in row["args"]


async def test_every_path_writes_a_step_row_with_reason_and_rule(make_executor, db, task_factory) -> None:
    task = task_factory()
    ex = make_executor(approver=FakeApprover("rejected"))
    await ex.run("spotify.control", {"action": "next"}, task, "why: allow path")
    await ex.run("app.open", {"app": "bank_app"}, task, "why: deny path")
    await ex.run("chat.send", {"name": "A", "text": "hi"}, task, "why: ask path")
    await ex.run("shell.run", {"cmd": "del"}, task, "why: unknown tool path")
    await ex.run("app.open", {}, task, "why: bad args path")
    rows = db.steps_for(task.id)
    assert [r["n"] for r in rows] == [1, 2, 3, 4, 5]
    assert [r["rule"] for r in rows] == [
        "apps.spotify.act", "never:bank_app", "defaults.send", "unknown_tool", "executor_error",
    ]
    for row in rows:
        assert row["reason"].startswith("why:")
        assert row["decision_reason"]
        assert row["verdict"] in {"allow", "ask", "deny"}
    assert len(task.steps) == 5


async def test_unknown_tool_is_denied(make_executor, connector, task_factory) -> None:
    step = await make_executor().run("shell.run", {"cmd": "del *"}, task_factory(), "brain asked")
    assert (step.decision.verdict, step.decision.rule) == ("deny", "unknown_tool")
    assert connector.calls == []


async def test_error_before_connector_means_no_run(make_executor, connector, task_factory) -> None:
    step = await make_executor().run("app.open", {}, task_factory(), "missing app arg")
    assert (step.decision.verdict, step.decision.rule) == ("deny", "executor_error")
    assert connector.calls == []


async def test_approval_logging_failure_means_no_run(make_executor, connector, activity, task_factory, monkeypatch) -> None:
    def broken(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(activity, "record_approval", broken)
    approver = FakeApprover("approved")
    step = await make_executor(approver=approver).run("chat.send", {"name": "A", "text": "x"}, task_factory(), "r")
    assert connector.calls == []
    assert step.decision.rule == "executor_error"


async def test_kill_switch_mid_task_stops_next_action(make_executor, connector, kill_switch, task_factory) -> None:
    connector.responses["spotify.control"] = lambda tool, args: (kill_switch.trip("stop"), "skipped")[1]
    task = task_factory()
    ex = make_executor()
    first = await ex.run("spotify.control", {"action": "next"}, task, "skip")
    second = await ex.run("spotify.control", {"action": "next"}, task, "skip again")
    assert first.decision.verdict == "allow"
    assert (second.decision.verdict, second.decision.rule) == ("deny", "kill_switch")
    assert len(connector.calls) == 1


async def test_kill_switch_during_approval_wait_blocks_run(make_executor, connector, kill_switch, task_factory) -> None:
    approver = FakeApprover("approved", on_decide=lambda _a: kill_switch.trip("stop"))
    step = await make_executor(approver=approver).run("chat.send", {"name": "A", "text": "x"}, task_factory(), "r")
    assert connector.calls == []
    assert step.decision.rule == "kill_switch"


async def test_connector_error_is_reported_not_hidden(make_executor, connector, task_factory) -> None:
    connector.responses["spotify.control"] = RuntimeError("Spotify not running")
    step = await make_executor().run("spotify.control", {"action": "next"}, task_factory(), "skip")
    assert step.observation.startswith("error: RuntimeError")


async def test_otp_from_connector_is_redacted_everywhere(make_executor, connector, db, tmp_path, task_factory) -> None:
    connector.responses["desk.list"] = f"Messages: 'Your OTP is {OTP}', card {CARD}"
    task = task_factory()
    step = await make_executor().run("desk.list", {}, task, "look around")
    # What the brain would see:
    assert OTP not in step.observation and CARD not in step.observation
    assert "[REDACTED-OTP]" in step.observation
    # What the database holds:
    (row,) = db.steps_for(task.id)
    assert OTP not in str(row) and CARD not in str(row)
    # What the log file holds:
    log_text = (tmp_path / "logs" / "agent.log").read_text(encoding="utf-8")
    assert OTP not in log_text and CARD not in log_text
    assert "[REDACTED-OTP]" in log_text


async def test_secrets_in_args_and_errors_are_redacted(make_executor, connector, db, tmp_path, task_factory) -> None:
    connector.responses["chat.send"] = RuntimeError(f"failed to send code {OTP}")
    task = task_factory()
    approver = FakeApprover("approved")
    step = await make_executor(approver=approver).run(
        "chat.send", {"name": "Bank", "text": f"my otp is {OTP}"}, task, "reply"
    )
    assert approver.calls[0].call.args["text"] == f"my otp is {OTP}"  # the user sees the real draft
    assert connector.calls[0][1]["text"] == f"my otp is {OTP}"  # the connector gets the real text
    everything = str(step.model_dump()) + str(db.steps_for(task.id)) + str(db.approvals_for(task.id))
    everything += (tmp_path / "logs" / "agent.log").read_text(encoding="utf-8")
    assert OTP not in everything


# ------------------------------------------------- write-ahead log
class Crash(BaseException):
    """Stands in for the process dying mid-action (not an ordinary Exception)."""


async def test_write_ahead_row_exists_while_connector_runs(make_executor, connector, db, task_factory) -> None:
    task = task_factory()
    seen: list[list[dict]] = []
    connector.responses["spotify.control"] = lambda tool, args: (seen.append(db.steps_for(task.id)), "skipped")[1]
    await make_executor().run("spotify.control", {"action": "next"}, task, "skip")
    (during,) = seen
    assert [(r["state"], r["observation"]) for r in during] == [("about_to_run", "about to run")]
    (after,) = db.steps_for(task.id)
    assert after["state"] == "finished"
    assert after["observation"] == "skipped"


async def test_crash_after_connector_still_leaves_the_row(make_executor, connector, db, task_factory) -> None:
    connector.responses["spotify.control"] = Crash("power cut")
    task = task_factory()
    with pytest.raises(Crash):
        await make_executor().run("spotify.control", {"action": "next"}, task, "skip")
    (row,) = db.steps_for(task.id)
    assert (row["state"], row["tool"], row["rule"]) == ("about_to_run", "spotify.control", "apps.spotify.act")


async def test_failure_to_complete_the_row_leaves_the_trace(make_executor, connector, activity, db, task_factory, monkeypatch) -> None:
    def broken(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(activity, "finish_step", broken)
    task = task_factory()
    with pytest.raises(OSError):
        await make_executor().run("spotify.control", {"action": "next"}, task, "skip")
    assert len(connector.calls) == 1  # the action did happen...
    (row,) = db.steps_for(task.id)
    assert row["state"] == "about_to_run"  # ...and the trace survives


async def test_write_ahead_failure_means_no_run(make_executor, connector, activity, db, task_factory, monkeypatch) -> None:
    def broken(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(activity, "begin_step", broken)
    task = task_factory()
    step = await make_executor().run("spotify.control", {"action": "next"}, task, "skip")
    assert connector.calls == []
    assert step.decision.rule == "executor_error"
    (row,) = db.steps_for(task.id)
    assert row["state"] == "finished"


async def test_refusals_are_written_once_as_finished(make_executor, db, task_factory) -> None:
    task = task_factory()
    await make_executor().run("app.open", {"app": "bank_app"}, task, "open the bank app")
    (row,) = db.steps_for(task.id)
    assert (row["state"], row["verdict"]) == ("finished", "deny")


async def test_write_ahead_row_is_redacted(make_executor, connector, db, task_factory) -> None:
    connector.responses["chat.send"] = Crash("power cut")
    task = task_factory()
    with pytest.raises(Crash):
        await make_executor(approver=FakeApprover("approved")).run(
            "chat.send", {"name": "Bank", "text": f"otp {OTP}"}, task, "reply")
    assert OTP not in str(db.steps_for(task.id))


# ------------------------------------------------- clean stop
async def test_stop_ends_the_task_instead_of_piling_up_denials(make_executor, connector, db, kill_switch, task_factory) -> None:
    from agent.core.executor import TaskStopped

    task = task_factory()
    ex = make_executor()
    await ex.run("spotify.control", {"action": "next"}, task, "skip")
    kill_switch.trip("stop")
    stopped = await ex.run("spotify.control", {"action": "next"}, task, "skip again")
    assert stopped.decision.rule == "kill_switch"
    assert task.status == "stopped"
    assert task.ended_at is not None
    with pytest.raises(TaskStopped):
        await ex.run("desk.list", {}, task, "look")
    assert len(db.steps_for(task.id)) == 2  # one refusal, not a pile
    assert len(connector.calls) == 1


async def test_stop_during_approval_marks_task_stopped(make_executor, kill_switch, task_factory) -> None:
    task = task_factory()
    approver = FakeApprover("approved", on_decide=lambda _a: kill_switch.trip("stop"))
    await make_executor(approver=approver).run("chat.send", {"name": "A", "text": "x"}, task, "r")
    assert task.status == "stopped"
