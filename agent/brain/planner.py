"""The planner: one request, one locked plan, one tool at a time through executor.run(), and an honest report.

It never calls a connector and never decides what is allowed: the executor does both. What it owns is the order (plan first), the
limits (moves, failures, refusals, questions, time) and the report, which code builds from the task's own steps. The brain's claim can
only be lowered, never raised.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Literal, Protocol

from agent.connectors.agent_tools import offered_tools, scope_from_args
from agent.connectors.base import Catalogue, ToolSpec
from agent.core.executor import Executor
from agent.core.kill_switch import KillSwitch
from agent.core.models import Command, Step, Task, TaskScope, utcnow
from agent.core.policy import Policy
from agent.core.redact import redact
from agent.records import Records

from .base import Brain, FinalText, ToolInfo, ToolRequest
from .prompt import wrap_untrusted

MAX_BAD_PLANS = 2
MAX_REFUSALS = 3
MAX_FAILS_SAME_CALL = 2
MAX_QUESTIONS = 3
HIDDEN_NUMBER = "[HIDDEN-NUMBER]"
_KILL_POLL_S = 0.05
_SPLIT_CODE = re.compile(r"(?<!\w)\d{3}[ -]\d{3}(?!\w)")
_NUMBER = re.compile(r"(?<!\w)\d{4,8}(?!\w)")

Outcome = Literal["done", "partly_done", "not_done"]


class Asker(Protocol):
    """Something that can put a question to the user. Not an Approver: an answer is only text."""

    async def ask(self, message: str) -> str | None: ...


def redact_answer(answer: str, kinds: Sequence[str]) -> str:
    """What the brain may see of an answer: the usual redaction, then every standalone number of 4 to 8 digits (also written as
    "123 456" or "123-456") is hidden, because the brain writes the question and could ask for a code without using a word that
    gives it away. Two limits: a 4-digit code that looks like a year (1900-2099) is NOT hidden, and a typed password can't be detected."""

    def number(match: re.Match[str]) -> str:
        digits = match.group(0)
        return digits if len(digits) == 4 and 1900 <= int(digits) <= 2099 else HIDDEN_NUMBER

    return _NUMBER.sub(number, _SPLIT_CODE.sub(HIDDEN_NUMBER, redact(answer, kinds)))


def is_confirmed(tool: str, result: str) -> bool:
    """Did the connector itself confirm this action? Decided by the tool and how its result STARTS, never by words inside it.
    `result` is without the executor's "approved; ". Anything not listed here is not confirmed."""
    if tool.startswith("files."):
        start = {"files.move": "moved ", "files.delete": "moved ", "files.copy": "copied ", "files.undo_last": "undid the "}.get(tool)
        # The files connector marks a failed check at the END; that mark can only take a confirmation away.
        return start is not None and result.startswith(start) and not result.endswith("(NOT verified)")
    if tool in ("spotify.control", "spotify.play"):
        return result.startswith(("verified ", "verified: "))
    if tool.startswith("browser."):
        return result.startswith("verified: ")
    return False


# ---------------------------------------------------------------- what a step did
def _executed(step: Step) -> bool:
    """True if the connector was called."""
    if step.decision.verdict == "deny":
        return False
    if step.decision.verdict == "ask":
        return step.observation.startswith("approved; ")
    return not step.observation.startswith("not approved (")


def _result(step: Step) -> str:
    return step.observation.removeprefix("approved; ") if step.decision.verdict == "ask" else step.observation


def _kind(step: Step) -> Literal["ran", "failed", "refused"]:
    if not _executed(step):
        # A connector that could not prepare the call (not found, outside the folders) is a failure; the rest is a refusal.
        return "failed" if step.decision.rule in ("executor_error", "unknown_tool") else "refused"
    result = _result(step)
    if result.startswith("error: "):
        return "failed"
    if step.tool.startswith("browser.") and result.startswith("REFUSED:"):
        return "refused"
    return "ran"


def _one_line(text: str, limit: int = 300) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:limit]


# ---------------------------------------------------------------- the report
@dataclass(frozen=True)
class ActionLine:
    step: int
    tool: str
    result: str
    confirmed: bool = False


@dataclass(frozen=True)
class Report:
    status: Outcome
    verified: bool
    reason: str  # why the task ended
    explanation: str = ""  # what the verified flag rests on
    ran: tuple[ActionLine, ...] = ()
    failed: tuple[ActionLine, ...] = ()
    refused: tuple[ActionLine, ...] = ()
    read_steps: tuple[int, ...] = ()  # cited evidence that is a read
    scope: TaskScope | None = None
    taint_sources: tuple[str, ...] = ()
    brain_summary: str = ""  # the brain's own words; nothing in code checks them
    never_confirmed: tuple[str, ...] = ()  # action tools the plan named that have no confirmed run

    def render(self) -> str:
        """Code-built facts first; the brain's words last, marked, and quoted line by line so they can't look like the rest."""
        lines = [f"Status: {self.status} ({'verified' if self.verified else 'not verified'})", f"Ended because: {self.reason}"]
        if self.explanation:
            lines.append(self.explanation)
        if self.verified:
            lines.append("Verified means the tool confirmed the action, not that the result is what you wanted.")
        for title, actions in (("Actions that ran", self.ran), ("Actions that failed", self.failed),
                               ("Refused or not approved", self.refused)):
            if actions:
                lines.append(f"{title}:")
                for a in actions:
                    mark = ("confirmed" if a.confirmed else "not confirmed") + ": " if actions is self.ran else ""
                    lines.append(f"  step {a.step} {a.tool}: {mark}{a.result}")
        if self.never_confirmed:
            lines.append(f"Planned actions with no confirmed run: {', '.join(self.never_confirmed)}")
        if self.scope is not None:
            lines.append(f"Plan: tools {', '.join(self.scope.tools) or 'none'}; sites {', '.join(self.scope.sites) or 'none'}; "
                         f"folders {', '.join(self.scope.folders) or 'none'}")
        if self.taint_sources:
            lines.append(f"Outside content read from: {', '.join(self.taint_sources)}")
        if self.brain_summary:
            lines.append("The brain's own words (not checked):")
            lines += [f"  > {line}" for line in self.brain_summary.splitlines()]
        return "\n".join(lines)


# ---------------------------------------------------------------- ways a task ends early
class _Stop(Exception):
    def __init__(self, reason: str, refusals: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.refusals = refusals


class _Killed(Exception):
    pass


@dataclass
class _Run:
    task: Task
    offered: dict[str, ToolSpec]
    bad_plans: int = 0
    refusals: int = 0
    questions: int = 0
    refused: dict[str, str] = field(default_factory=dict)  # call -> what the brain was told
    failures: dict[str, int] = field(default_factory=dict)
    finished: tuple[str, str, list[int]] | None = None  # claimed outcome, summary, evidence


class Planner:
    def __init__(
        self,
        *,
        executor: Executor,
        catalogue: Catalogue,
        policy: Policy,  # only to ask which tools may be offered; every decision is the executor's
        db: Records,
        kill_switch: KillSwitch,
        brain_factory: Callable[[], Brain],
        asker: Asker,
        redact_kinds: Sequence[str],
        max_steps: int = 15,
        brain_timeout_s: float = 120.0,
        ask_timeout_s: float = 600.0,
    ) -> None:
        self._executor = executor
        self._catalogue = catalogue
        self._policy = policy
        self._db = db
        self._kill = kill_switch
        self._brain_factory = brain_factory
        self._asker = asker
        self._kinds = tuple(redact_kinds)
        self._max_steps = max_steps
        self._brain_timeout = brain_timeout_s
        self._ask_timeout = ask_timeout_s

    # ------------------------------------------------------------- entry
    async def handle(self, text: str) -> Report:
        return await self._planned(Command(text=text, source="text"))

    def _save(self, task: Task, text: str) -> bool:
        try:
            self._db.save_task(task, redact(text, self._kinds))
        except Exception:  # noqa: BLE001 - whatever is wrong with the database
            return False
        return True

    # ------------------------------------------------------------- the loop
    async def _planned(self, command: Command) -> Report:
        task = Task.for_brain(command)
        task.status = "running"
        if not self._save(task, command.text):
            return Report("not_done", False, "I couldn't record the task, so nothing was run.")
        run: _Run | None = None
        brain: Brain | None = None
        reason, early, killed, refused = "The brain finished.", False, False, False
        try:
            if self._kill.is_on():
                raise _Killed
            run = _Run(task, offered_tools(self._catalogue, self._policy))
            brain = await self._from_brain(self._make_brain)
            tools = tuple(ToolInfo(s.name, s.description, dict(s.params)) for s in run.offered.values())
            await self._from_brain(lambda: brain.start(redact(command.text, self._kinds), tools))
            observation: str | None = None
            for _ in range(self._max_steps):  # every move counts, valid or not
                if self._kill.is_on():
                    raise _Killed
                move = await self._from_brain(lambda: brain.next(observation))
                if self._kill.is_on():
                    raise _Killed
                observation = await self._move(run, move)  # finished before the brain is asked again: one move at a time
                if run.finished is not None:
                    break
            else:
                raise _Stop(f"Reached the limit of {self._max_steps} moves.")
        except _Killed:
            reason, early, killed = "The kill switch stopped the task.", True, True
        except _Stop as stop:
            reason, early, refused = stop.reason, True, stop.refusals
        except asyncio.CancelledError:
            self._close_task(task, command.text, self._judge(task, None, [], True, "Cancelled."), killed=True)
            raise
        except Exception as exc:  # noqa: BLE001 - report it, never crash
            reason, early = f"Stopped on an internal error ({type(exc).__name__}).", True
        finally:
            if brain is not None:
                await self._close_brain(brain)
        claimed, summary, cited = run.finished if run is not None and run.finished is not None else (None, "", [])
        report = self._judge(task, claimed, cited, early, reason)
        report = replace(report, brain_summary=redact(summary, self._kinds)[:2000])
        return self._close_task(task, command.text, report, killed=killed, refused=refused)

    async def _make_brain(self) -> Brain:
        return self._brain_factory()

    async def _watch(self, make: Callable[[], Awaitable[Any]], timeout: float) -> Any:
        """Await something that may hang, giving up at the timeout or as soon as the kill switch is on."""
        waiting = asyncio.ensure_future(make())
        waiting.add_done_callback(lambda f: None if f.cancelled() else f.exception())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        try:
            while True:
                if self._kill.is_on():
                    raise _Killed
                done, _ = await asyncio.wait({waiting}, timeout=min(_KILL_POLL_S, max(0.0, deadline - loop.time())))
                if done:
                    if waiting.cancelled():
                        raise RuntimeError("it cancelled itself")
                    return waiting.result()
                if loop.time() >= deadline:
                    raise TimeoutError
        finally:
            if not waiting.done():
                waiting.cancel()

    async def _from_brain(self, make: Callable[[], Awaitable[Any]]) -> Any:
        try:
            return await self._watch(make, self._brain_timeout)
        except _Killed:
            raise
        except TimeoutError:
            raise _Stop("The brain took too long.") from None
        except Exception as exc:  # noqa: BLE001
            raise _Stop(f"The brain failed ({type(exc).__name__}).") from None

    async def _close_brain(self, brain: Brain) -> None:
        try:
            closing = asyncio.ensure_future(brain.close())
            closing.add_done_callback(lambda f: None if f.cancelled() else f.exception())
            done, _ = await asyncio.wait({closing}, timeout=min(self._brain_timeout, 10.0))
            if not done:
                closing.cancel()
        except Exception:  # noqa: BLE001 - closing must never replace the report
            pass

    # ------------------------------------------------------------- one move
    async def _move(self, run: _Run, move: Any) -> str:
        """Handle one move and return what the brain is told. A move that is not executed says so and has no step number."""
        planned = run.task.scope is not None
        if isinstance(move, FinalText) and isinstance(move.text, str):
            if not planned:
                return self._no_plan(run, "Call agent.plan first.")
            run.finished = ("done", move.text, [])  # a claim with no evidence: the report will lower it
            return ""
        if not isinstance(move, ToolRequest) or not isinstance(move.tool, str):
            raise _Stop("The brain returned something that is not a move.")
        tool = move.tool
        if not planned and tool != "agent.plan":
            return self._no_plan(run, "Call agent.plan first.")
        if planned and tool == "agent.plan":
            return "Nothing ran. The plan is already locked and cannot be changed."
        if tool not in run.offered:
            return "Nothing ran. That tool is not offered to you."
        try:
            if not isinstance(move.args, dict) or not all(isinstance(k, str) for k in move.args):
                raise TypeError
            args = json.loads(json.dumps(move.args))  # plain values only, and our own copy
        except (TypeError, ValueError, RecursionError):
            refusal = "The arguments must be an object of plain values."
            return self._no_plan(run, refusal) if tool == "agent.plan" else f"Nothing ran. {refusal}"
        if tool == "agent.ask_user" and run.questions >= MAX_QUESTIONS:
            return f"Nothing ran. All {MAX_QUESTIONS} questions for this task are used."

        # A refused call is never run again. A changed form of it (another spelling of a path, an extra argument) cannot always be
        # recognised as the same call; MAX_REFUSALS is what bounds that.
        key = f"{tool} {json.dumps(args, sort_keys=True)}"
        if key in run.refused:
            self._count_refusal(run)
            return f"Nothing ran. This exact call was refused or not approved before:\n{run.refused[key]}"

        reason = move.reason[:200] if isinstance(move.reason, str) else ""
        step = await self._executor.run(tool, args, run.task, reason=reason)
        if step.decision.rule == "kill_switch" or (self._kill.is_on() and not _executed(step)):
            raise _Killed
        if self._kill.is_on():  # it was already running; the step is in the task and will be reported
            raise _Killed
        if tool.startswith("agent."):
            return await self._agent_move(run, tool, args, step)

        source = tool + (f" on {step.call.site}" if step.call is not None and step.call.site else "")
        wrapped = wrap_untrusted(step.observation, source)
        told = f"Step {step.n} ran.\n{wrapped}" if _executed(step) else f"Nothing ran.\n{wrapped}"
        kind = _kind(step)
        if kind == "failed":
            run.failures[key] = run.failures.get(key, 0) + 1
            if run.failures[key] >= MAX_FAILS_SAME_CALL:
                raise _Stop("The same call failed twice.")
        elif kind == "refused":
            run.refused[key] = wrapped
            self._count_refusal(run)
        return told

    def _no_plan(self, run: _Run, why: str) -> str:
        run.bad_plans += 1
        if run.bad_plans >= MAX_BAD_PLANS:
            raise _Stop("No valid plan was given.")
        return f"Nothing ran. {why}"

    def _count_refusal(self, run: _Run) -> None:
        run.refusals += 1
        if run.refusals >= MAX_REFUSALS:
            raise _Stop(f"{MAX_REFUSALS} calls were refused or not approved.", refusals=True)

    async def _agent_move(self, run: _Run, tool: str, args: dict[str, Any], step: Step) -> str:
        """Apply the effect of an agent tool, only after the executor allowed it."""
        if step.decision.verdict != "allow" or not _executed(step) or step.observation.startswith("error: "):
            why = step.decision.reason  # our connector's fixed words
            return self._no_plan(run, why) if tool == "agent.plan" else f"Nothing ran. {why}"
        if tool == "agent.plan":
            run.task.lock_scope(scope_from_args(args, run.offered))
            return f"Step {step.n}: the plan is locked."
        if tool == "agent.finish":
            run.finished = (args["outcome"], args["summary"], list(args.get("evidence", [])))
            return ""
        run.questions += 1
        answer = await self._ask(run.task, args["question"])
        return f"Step {step.n}: {'no answer' if answer is None else 'the user answered: ' + answer}"

    async def _ask(self, task: Task, question: str) -> str | None:
        shown = task.taint_sources[:3]
        more = len(task.taint_sources) - len(shown)
        read = (f"Read before this question: {', '.join(shown)}" + (f" and {more} more" if more > 0 else "") + "."
                if shown else "Nothing from outside was read before this question.")
        message = ("The agent has a question. This is not an approval: nothing runs because of your answer.\n"
                   f"{read}\nNever type passwords or codes here.\n\n"
                   f"Question (written by the AI): {_one_line(redact(question, self._kinds), 500)}")
        try:
            answer = await self._watch(lambda: self._asker.ask(message), self._ask_timeout)
        except _Killed:
            raise
        except Exception:  # noqa: BLE001 - a timeout or a broken asker is simply no answer
            return None
        if not isinstance(answer, str) or not answer.strip():
            return None
        return redact_answer(answer.strip()[:2000], self._kinds)

    # ------------------------------------------------------------- the report
    def _judge(self, task: Task, claimed: str | None, cited: list[int], early: bool, reason: str) -> Report:
        ran: list[ActionLine] = []
        failed: list[ActionLine] = []
        refused: list[ActionLine] = []
        evidence: dict[int, ActionLine | None] = {}  # steps that may be cited: None for a read
        for step in task.steps:
            spec = self._catalogue.spec(step.tool)
            risk = step.call.risk if step.call is not None else spec.risk if spec is not None else None
            if risk is None or risk == "meta":
                continue
            kind = _kind(step)
            line = ActionLine(step.n, step.tool, _one_line(_result(step)),
                              confirmed=kind == "ran" and risk != "read" and is_confirmed(step.tool, _result(step)))
            if kind == "ran":
                evidence[step.n] = None if risk == "read" else line
            if risk != "read":
                {"ran": ran, "failed": failed, "refused": refused}[kind].append(line)

        # A cited bookkeeping step (the plan, a question) that ran is left out: never evidence, and not a bad citation either.
        bookkeeping = {s.n for s in task.steps if s.tool.startswith("agent.") and _kind(s) == "ran"}
        cited = [n for n in cited if n not in bookkeeping]
        valid = [n for n in cited if n in evidence]
        cited_actions = [line for n in valid if (line := evidence[n]) is not None]
        reads = tuple(n for n in valid if evidence[n] is None)
        fallback: Outcome = "partly_done" if any(a.confirmed for a in ran) else "not_done"
        status: Outcome = "not_done"
        if early:
            status = fallback
        elif claimed == "done":
            backed = bool(valid) and len(valid) == len(cited) and all(a.confirmed for a in cited_actions)
            status = "done" if backed else fallback
        elif claimed == "partly_done":
            status = "partly_done" if valid or fallback == "partly_done" else "not_done"
        # A "done" that rests on reading only, while an action the plan named was refused or failed and never worked.
        missed: list[str] = []
        if claimed == "done" and status == "done" and not any(a.confirmed for a in cited_actions):
            planned = set(task.scope.tools) if task.scope is not None else set()
            never_worked = planned - {a.tool for a in ran if a.confirmed}
            missed = sorted({a.tool for a in (*failed, *refused) if a.tool in never_worked})
            if missed:
                status = fallback
        # A "done" when the plan named actions and not one of them has a confirmed run.
        planned_actions = sorted({t for t in (task.scope.tools if task.scope is not None else ())
                                  if (spec := self._catalogue.spec(t)) is not None and spec.risk not in ("read", "meta")})
        worked = {a.tool for a in ran if a.confirmed}
        never = tuple(t for t in planned_actions if t not in worked)
        untouched = claimed == "done" and status == "done" and bool(planned_actions) and len(never) == len(planned_actions)
        if untouched:
            status = fallback
        verified = status == "done" and any(a.confirmed for a in cited_actions) and all(a.confirmed for a in ran)

        notes: list[str] = []
        if missed:
            notes.append(f"Lowered from done: the plan named {', '.join(missed)}, which was refused or failed and never worked.")
        if untouched:
            notes.append(f"Lowered from done: the plan named {', '.join(planned_actions)}, and no planned action has a confirmed run.")
        if verified:
            notes.append(f"Confirmed by the tool that did it: step {', '.join(str(a.step) for a in cited_actions)}.")
        elif reads and not cited_actions:
            notes.append("Not verified: the evidence is only what was read, and the code cannot check that the answer is correct.")
        else:
            notes.append("Not verified: no confirmed action supports the whole result.")
        notes += [f"Based on what was read in step {n}." for n in reads]
        if len(valid) < len(cited):
            notes.append("Some cited steps are not evidence (they did not run, failed, or do not exist).")
        return Report(status, verified, reason, " ".join(notes), tuple(ran), tuple(failed), tuple(refused), reads,
                      task.scope, task.taint_sources, never_confirmed=never)

    def _close_task(self, task: Task, text: str, report: Report, *, killed: bool = False, refused: bool = False) -> Report:
        if killed:
            task.status = "stopped"
        elif report.status == "done":
            task.status = "done"
        elif refused and report.status == "not_done":
            task.status = "refused"
        else:
            task.status = "failed"
        confirmed = [str(a.step) for a in report.ran if a.confirmed]
        task.result = redact(f"{report.status}: {report.reason} {report.brain_summary}".strip(), self._kinds)
        task.evidence = f"confirmed steps: {', '.join(confirmed)}" if confirmed else "no confirmed action"
        task.ended_at = utcnow()
        if not self._save(task, text):
            return replace(report, reason=f"{report.reason} (I couldn't save the task's final record.)")
        return report
