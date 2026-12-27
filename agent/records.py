"""What one run remembers, in memory: its task, its steps, its approvals and the undo list for file moves and copies.

Why a separate class: the executor writes a step BEFORE it runs a real action (write-ahead) and completes it after, so an
action that was attempted can never be missing from the record. Nothing here is written to disk.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from agent.core.models import Approval, Step, Task, utcnow


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


class Records:
    def __init__(self) -> None:
        self._tasks: dict[str, dict[str, Any]] = {}
        self._steps: list[dict[str, Any]] = []
        self._approvals: dict[str, dict[str, Any]] = {}
        self._file_ops: list[dict[str, Any]] = []
        self._next_op = 0

    # ---------------------------------------------------------------- tasks
    def save_task(self, task: Task, command_text: str = "") -> None:
        self._tasks[task.id] = {"id": task.id, "command": command_text, "source": task.source, "kind": task.kind,
                                "status": task.status, "result": task.result, "evidence": task.evidence}

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        row = self._tasks.get(task_id)
        return dict(row) if row else None

    # ---------------------------------------------------------------- steps
    def insert_step(self, task_id: str, step: Step, state: str = "finished") -> None:
        self._steps.append({"task_id": task_id, "n": step.n, "tool": step.tool, "args": _json(step.args),
                            "reason": step.reason, "verdict": step.decision.verdict, "rule": step.decision.rule,
                            "decision_reason": step.decision.reason, "observation": step.observation, "state": state})

    def finish_step(self, task_id: str, step: Step) -> None:
        """Complete a write-ahead row with the real result."""
        rows = [r for r in self._steps if r["task_id"] == task_id and r["n"] == step.n and r["state"] == "about_to_run"]
        if len(rows) != 1:
            raise LookupError(f"no write-ahead row for task {task_id} step {step.n}")
        rows[0].update(verdict=step.decision.verdict, rule=step.decision.rule, decision_reason=step.decision.reason,
                       observation=step.observation, args=_json(step.args), state="finished")

    def steps_for(self, task_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in sorted(self._steps, key=lambda r: r["n"]) if r["task_id"] == task_id]

    # ------------------------------------------------------------ approvals
    def save_approval(self, approval: Approval, decided_at: datetime | None = None) -> None:
        self._approvals[approval.id] = {
            "id": approval.id, "task_id": approval.task_id, "tool": approval.call.tool, "args": _json(approval.call.args),
            "summary": approval.summary, "status": approval.status, "kind": approval.kind, "app": approval.call.app,
            "channel": approval.channel, "expires_at": approval.expires_at.isoformat(),
            "site": approval.call.site, "decided_at": decided_at.isoformat() if decided_at else None}

    def approvals_for(self, task_id: str) -> list[dict[str, Any]]:
        return [dict(r) for r in self._approvals.values() if r["task_id"] == task_id]

    # ------------------------------------------------------------ undo records
    def add_file_op(self, op: str, src: str, dest: str, keep: int = 50) -> int:
        """Record one move/copy; only the newest `keep` records are kept."""
        self._next_op += 1
        self._file_ops.append({"id": self._next_op, "op": op, "src": src, "dest": dest, "at": utcnow().isoformat(),
                               "undone_at": None})
        del self._file_ops[:-keep]
        return self._next_op

    def last_file_op(self) -> dict[str, Any] | None:
        return next((dict(r) for r in reversed(self._file_ops) if r["undone_at"] is None), None)

    def mark_file_op_undone(self, op_id: int) -> None:
        for row in self._file_ops:
            if row["id"] == op_id:
                row["undone_at"] = utcnow().isoformat()

    def close(self) -> None:
        """Nothing to release; here so callers can treat this like a store."""
