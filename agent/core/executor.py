"""Executor: the ONE path every action takes.

    resolve tool -> policy check -> ask the user if needed -> focus guard -> rate limit
    -> kill-switch re-check -> write-ahead "about to run" row -> connector -> redact -> complete the row

Why one path: every caller goes through run(), so nothing can skip policy.
FAIL CLOSED: an error anywhere before the connector runs (the write-ahead row included)
means the action does NOT run, and the refusal is still logged.
Every call of a known, non-meta tool taints the task (its result or error may carry outside text), after that call's
own policy check and before anything runs.
After a kill-switch refusal the task is marked "stopped" and further run() calls on it raise
TaskStopped instead of piling up denied rows.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from datetime import timedelta
from typing import Any

from agent.connectors.base import SAFE_ERROR_CODES, Catalogue, ToolError, UnknownTool

from .activity import ActivityLog
from .approvals import Approver, request_approval
from .focus import FocusGuard
from .kill_switch import KillSwitch
from .models import Approval, ApprovalStatus, Decision, Step, Task, ToolCall, utcnow
from .policy import Policy
from .rate_limit import RateLimiter
from .redact import redact, redact_value


def _deny(rule: str, reason: str) -> Decision:
    return Decision(verdict="deny", rule=rule, reason=reason)


KILL_DECISION = _deny("kill_switch", "Everything is stopped (the kill switch is on).")


def withhold_args(args: Any, names: Sequence[str]) -> tuple[dict[str, Any], list[str]]:
    """Replace the sensitive args with "[withheld: N chars]".

    Returns the cleaned args and the original secret strings (to scrub them out of messages)."""
    if not isinstance(args, dict):
        return {"_raw": "[withheld]"}, [str(args)] if args is not None else []
    clean = dict(args)
    secrets: list[str] = []
    for name in names:
        if name in clean:
            value = clean[name]
            if isinstance(value, str):
                secrets.append(value)
                clean[name] = f"[withheld: {len(value)} chars]"
            else:
                clean[name] = "[withheld]"
    return clean, secrets


def _scrub(text: str, secrets: Sequence[str]) -> str:
    for secret in sorted(secrets, key=len, reverse=True):
        if len(secret) >= 3:
            text = text.replace(secret, "[withheld]")
    return text


_CODE = re.compile(r"^([a-z_]+):")
_MAX_SOURCE = 60
_SHOWN_SOURCES = 3
_SCOPE_PARTS = {
    "none": "no plan was agreed for this task",
    "tool": "the tool {tool} is not in it",
    "site": "the website {site} is not in it",
    "folder": "{tool} touches something outside the planned folders",
    "unchecked": "what {tool} touches can't be checked against it",
}


def _label(text: str) -> str:
    """A short printable name (a site host or a tool name) for a taint source or an approval note."""
    return "".join(c for c in text if c.isprintable())[:_MAX_SOURCE]


_ID = re.compile(r"^[a-z]+(-[a-z]+)?:\d+(#e\d+)?$")  # "firefox:12", "chrome-school:845#e7": the only args safe to keep


def _only_ids(args: dict[str, Any]) -> dict[str, Any]:
    """A call that failed before it was even understood: keep real ids and numbers, withhold any other text,
    because a mistyped command can have a secret where an id should be."""
    return {k: (v if isinstance(v, (bool, int, float)) or v is None or (isinstance(v, str) and _ID.match(v))
                else f"[withheld: {len(v)} chars]" if isinstance(v, str) else "[withheld]") for k, v in args.items()}


class TaskStopped(RuntimeError):
    """The task was stopped by the kill switch; the caller must end it, not keep stepping."""


class Executor:
    def __init__(
        self,
        *,
        catalogue: Catalogue,
        policy: Policy,
        approver: Approver,
        activity: ActivityLog,
        kill_switch: KillSwitch,
        redact_kinds: Sequence[str],
        approval_timeout_s: float,
        focus_guard: FocusGuard | None = None,
        rate_limiter: RateLimiter | None = None,
    ) -> None:
        self._focus = focus_guard
        self._rate = rate_limiter
        self._catalogue = catalogue
        self._policy = policy
        self._approver = approver
        self._activity = activity
        self._kill = kill_switch
        self._kinds = tuple(redact_kinds)
        self._timeout = approval_timeout_s

    async def run(self, tool: str, args: dict[str, Any], task: Task, reason: str) -> Step:
        """Run one requested action for a task and return the logged Step."""
        if task.status == "stopped":
            raise TaskStopped(f"task {task.id} was stopped; no more steps")
        n = len(task.steps) + 1
        call: ToolCall | None = None
        go = False
        observation = ""
        try:
            call = await self._catalogue.resolve(tool, args)
            decision = self._policy.check(call, task)
            if decision.verdict == "allow":
                go = True
            elif decision.verdict == "ask":
                status, note = await self._ask(task, call, prefix=self._scope_note(call, task))
                go = status == "approved"  # ONLY an explicit approval runs it
                if not go:
                    observation = f"not approved ({status})" + (f": {note}" if note else "")
            else:  # "deny" or anything unexpected
                observation = f"refused: {decision.reason}"
            # Focus guard: a tool that takes the screen waits for the user to pause,
            # else asks them. Skipped when they have just approved this very action.
            if go and decision.verdict == "allow" and self._takes_focus(tool) and self._focus is not None:
                if not await self._focus.wait_for_pause():
                    status, note = await self._ask(
                        task, call, prefix="You're using the laptop right now. OK to take the screen for: ",
                        kind="focus")
                    go = status == "approved"
                    if not go:
                        observation = f"not approved ({status}): the user was busy; I didn't take the screen"
            # Rate limit: past N actions a minute, something may be looping: ask.
            if go and self._rate is not None and call.risk != "meta" and self._rate.over(call.risk):
                status, note = await self._ask(
                    task, call, kind="rate_limit",
                    prefix=(f"I've run {self._rate.used(call.risk)} {'read-only ' if call.risk == 'read' else ''}actions in the last minute "
                            f"(limit {self._rate.limit_for(call.risk)}); "
                            "something may be looping. Carry on with: "))
                go = status == "approved"
                if go:
                    self._rate.reset(call.risk)
                else:
                    decision = _deny("rate_limit", f"More than {self._rate.limit_for(call.risk)} {'read-only ' if call.risk == 'read' else ''}actions in a minute and "
                                                   f"the user didn't say carry on ({status}).")
                    observation = f"refused: {decision.reason}"
            # Approval can take minutes; "stop" may have been said meanwhile.
            if go and self._kill.is_on():
                go = False
                decision = KILL_DECISION
                observation = f"refused: {decision.reason}"
            if go:
                # Write-ahead: if this row can't be written, the action doesn't run.
                pending = self._make_step(n, tool, args, call, decision, "about to run", reason)
                self._activity.begin_step(task, pending)
        except UnknownTool:
            go = False
            decision = _deny("unknown_tool", f"There is no tool called {tool!r}.")
            observation = f"refused: {decision.reason}"
        except Exception as exc:  # noqa: BLE001 - fail closed before the connector
            go = False
            what = str(exc)
            if self._sensitive(tool):  # the message may echo a mistyped secret: keep only its code word
                code = _CODE.match(what)
                if isinstance(exc, ToolError) and code and code.group(1) in SAFE_ERROR_CODES:
                    pass  # a fixed message that holds no user input: shown in full
                else:
                    what = f"{code.group(1)}: [details withheld]" if code else "[details withheld]"
            decision = _deny("executor_error", f"Couldn't prepare this action ({type(exc).__name__}: {what}), so it did not run.")
            observation = f"refused: {decision.reason}"
        finally:
            # After this call's own policy check and approval, before the connector runs; also when preparing failed.
            self._taint(task, tool, call)

        if go and call is not None:
            if self._rate is not None and call.risk != "meta":
                self._rate.record(call.risk)
            result = await self._execute(call)
            observation = f"approved; {result}" if decision.verdict == "ask" else result
            # Sensitive args are only kept when the action really ran (an error keeps them withheld).
            step = self._make_step(n, tool, args, call, decision, observation, reason,
                                   reveal=not result.startswith("error"))
            task.steps.append(step)
            self._activity.finish_step(task, step)  # completes the write-ahead row
        else:
            step = self._make_step(n, tool, args, call, decision, observation, reason)
            task.steps.append(step)
            self._activity.record_step(task, step)

        if decision.rule == "kill_switch":
            self._stop(task)
        return step

    def _taint(self, task: Task, tool: str, call: ToolCall | None) -> None:
        spec = self._catalogue.spec(tool) if isinstance(tool, str) else None
        if spec is None or spec.risk == "meta":  # an unknown tool or bookkeeping brings nothing from outside
            return
        site = _label(call.site) if call is not None and call.site else ""
        task.mark_tainted(site or _label(spec.name))  # built from our own facts, never page text or error text

    def _scope_note(self, call: ToolCall, task: Task) -> str:
        """The sentence that starts an approval when a brain-run task asks for something its plan does not cover."""
        if not task.guarded or call.risk not in ("act", "send", "irreversible"):
            return ""
        gap = self._policy.scope_gap(call, task.scope)
        if gap is None:
            return ""
        part = _SCOPE_PARTS[gap].format(tool=_label(call.tool), site=_label(call.site or ""))
        note = f"This is outside the plan for this request: {part}. "
        if task.taint_sources:
            shown = ", ".join(task.taint_sources[:_SHOWN_SOURCES])
            more = len(task.taint_sources) - _SHOWN_SOURCES
            note += f"Read before this: {shown}{f' and {more} more' if more > 0 else ''}. "
        return note

    @staticmethod
    def _stop(task: Task) -> None:
        task.status = "stopped"
        task.result = "Stopped: the kill switch is on."
        task.ended_at = utcnow()

    def _sensitive(self, tool: str) -> tuple[str, ...]:
        spec = self._catalogue.spec(tool) if isinstance(tool, str) else None
        return spec.sensitive_args if spec else ()

    def task_label(self, tool: str, args: Any) -> str:
        """A safe one-line description of a call for task rows and titles: no sensitive args."""
        names = self._sensitive(tool)
        shown = withhold_args(args, names)[0] if names else args
        return f"{tool} {shown}"

    def _takes_focus(self, tool: str) -> bool:
        spec = self._catalogue.spec(tool)
        return bool(spec and spec.takes_focus)

    async def explain(self, tool: str, args: dict[str, Any], task: Task) -> tuple[Decision, list[str]]:
        """What WOULD happen, without running anything ("why", and dry-run).

        Resolving may ask a connector a read-only question (which process owns a window, which
        site a tab shows); no action is taken, nothing is logged, nobody is asked.
        """
        lines: list[str] = []
        try:
            call = await self._catalogue.resolve(tool, args)
        except UnknownTool:
            return _deny("unknown_tool", f"There is no tool called {tool!r}."), [f"no tool called {tool!r} -> deny"]
        except Exception as exc:  # noqa: BLE001 - this is exactly what run() would refuse
            reason = f"Refused before the permission check ({type(exc).__name__}: {exc})."
            return _deny("prepare_error", reason), [f"the connector refused the arguments: {exc}"]
        what = f"tool {call.tool} (risk '{call.risk}')"
        if call.app:
            what += f", app {call.app!r}"
        if call.site:
            what += f", site {call.site}"
        lines.append(what)
        if task.status == "stopped":
            lines.append("the task is stopped; nothing more would run")
        decision, trace = self._policy.explain(call, task)
        lines += trace
        if decision.verdict != "deny":
            if self._takes_focus(tool) and self._focus is not None and decision.verdict == "allow":
                lines.append("takes the screen: the focus guard waits for you to pause, else asks")
            if self._rate is not None and call.risk != "meta":
                lines.append(f"rate limit: {self._rate.used(call.risk)} of {self._rate.limit_for(call.risk)} {'read-only ' if call.risk == 'read' else ''}actions used this minute"
                             + (" -> would ask first" if self._rate.over(call.risk) else ""))
        lines.append(f"=> {decision.verdict.upper()} ({decision.rule}): {decision.reason}")
        return decision, lines

    async def _ask(self, task: Task, call: ToolCall, prefix: str = "",
                   kind: str = "policy") -> tuple[ApprovalStatus, str]:
        approval = Approval(
            task_id=task.id,
            call=call,
            summary=prefix + self._summary(call),
            channel=self._approver.channel,  # type: ignore[arg-type]  # validated by pydantic
            expires_at=utcnow() + timedelta(seconds=self._timeout),
            kind=kind,  # type: ignore[arg-type]  # validated by pydantic
        )
        self._activity.record_approval(self._storable(approval, call, prefix))  # pending, visible before the user answers
        status, note = await request_approval(self._approver, approval, self._timeout)
        approval.status = status
        self._activity.record_approval(self._storable(approval, call, prefix), decided_at=utcnow())
        return status, note

    def _storable(self, approval: Approval, call: ToolCall, prefix: str) -> Approval:
        """The copy that is written to the database and log: the user sees the real summary, the disk never does."""
        names = self._sensitive(call.tool)
        if not names:
            return approval.model_copy(update={"call": call.model_copy(update={"paths": ()})})
        safe_args, secrets = withhold_args(call.args, names)
        safe_call = call.model_copy(update={"args": safe_args, "detail": _scrub(call.detail, secrets) if call.detail else None,
                                            "paths": ()})
        return approval.model_copy(update={"call": safe_call, "summary": prefix + self._summary(safe_call)})

    async def _execute(self, call: ToolCall) -> str:
        connector = self._catalogue.connector_for(call.tool)
        try:
            result = await connector.call(call.tool, dict(call.args))
        except Exception as exc:  # noqa: BLE001 - report honestly, never a false "done"
            return f"error: {type(exc).__name__}: {exc}"
        return result if isinstance(result, str) else str(result)

    @staticmethod
    def _summary(call: ToolCall) -> str:
        text = f"{call.tool} {json.dumps(call.args, ensure_ascii=False, default=str)}"
        return f"{text}  [{call.detail}]" if call.detail else text

    def _make_step(
        self, n: int, tool: str, args: Any, call: ToolCall | None,
        decision: Decision, observation: str, reason: str, reveal: bool = False,
    ) -> Step:
        """Build the Step with secrets redacted: this is what the brain and the log will see.

        Sensitive args (ToolSpec.sensitive_args) are withheld unless reveal=True, which only a call
        that actually ran without error gets."""
        k = self._kinds
        names = () if reveal else self._sensitive(tool)
        secrets: list[str] = []
        call_args = call.args if call else None
        if names:
            args, secrets = withhold_args(args, names)
            if call is not None:
                call_args = withhold_args(call.args, names)[0]
            else:
                args = _only_ids(args)

        def clean(text: str) -> str:
            return redact(_scrub(text, secrets), k)

        clean_args = redact_value(args, k)
        if not isinstance(clean_args, dict):
            clean_args = {"_raw": str(clean_args)}
        return Step(
            n=n,
            reason=clean(reason),
            tool=str(tool),
            args=clean_args,
            call=call.model_copy(update={"args": redact_value(call_args, k), "paths": (),
                                         "detail": clean(call.detail) if call.detail else None}) if call else None,
            decision=decision.model_copy(update={"reason": clean(decision.reason)}),
            observation=clean(observation),
        )
