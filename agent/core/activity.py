"""Activity log: every step and approval goes to the run's records and to agent.log.

Why redact again here: the executor already redacts, but this is the last door before data is
written to disk, so it redacts once more. Redaction is idempotent, so doing it twice is safe.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from agent.records import Records

from .models import Approval, Step, Task
from .redact import redact, redact_value


class ActivityLog:
    def __init__(self, db: Records, log_dir: str | Path | None, redact_kinds: Sequence[str]) -> None:
        self._db = db
        self._kinds = tuple(redact_kinds)
        # A private logger per instance, so tests and multiple logs never share handlers.
        self._logger = logging.getLogger(f"agent.activity.{uuid.uuid4().hex[:8]}")
        self._logger.setLevel(logging.INFO)
        self._logger.propagate = False
        self._handler: logging.Handler | None = None
        if log_dir is not None:
            folder = Path(log_dir)
            folder.mkdir(parents=True, exist_ok=True)
            self._handler = logging.FileHandler(folder / "agent.log", encoding="utf-8")
            self._handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
            self._logger.addHandler(self._handler)

    def _clean_step(self, step: Step) -> Step:
        k = self._kinds
        return step.model_copy(update={
            "reason": redact(step.reason, k),
            "args": redact_value(step.args, k),
            "observation": redact(step.observation, k),
            "decision": step.decision.model_copy(update={"reason": redact(step.decision.reason, k)}),
            "call": step.call.model_copy(update={"args": redact_value(step.call.args, k)}) if step.call else None,
        })

    def record_step(self, task: Task, step: Step) -> None:
        clean = self._clean_step(step)
        self._db.insert_step(task.id, clean)
        self._logger.info(
            "task=%s step=%d tool=%s verdict=%s rule=%s why=%r decision=%r result=%r",
            task.id[:8], clean.n, clean.tool, clean.decision.verdict, clean.decision.rule,
            clean.reason, clean.decision.reason, clean.observation[:300],
        )

    def begin_step(self, task: Task, step: Step) -> None:
        """Write-ahead: record "about to run" BEFORE a real connector call.

        If this fails, the executor does not run the action. If the process dies after the
        action, this row is the trace that it was attempted.
        """
        clean = self._clean_step(step)
        self._db.insert_step(task.id, clean, state="about_to_run")
        self._logger.info(
            "task=%s step=%d tool=%s ABOUT TO RUN rule=%s why=%r",
            task.id[:8], clean.n, clean.tool, clean.decision.rule, clean.reason,
        )

    def finish_step(self, task: Task, step: Step) -> None:
        """Complete the write-ahead row with the result."""
        clean = self._clean_step(step)
        self._db.finish_step(task.id, clean)
        self._logger.info(
            "task=%s step=%d tool=%s FINISHED verdict=%s result=%r",
            task.id[:8], clean.n, clean.tool, clean.decision.verdict, clean.observation[:300],
        )

    def record_approval(self, approval: Approval, decided_at: datetime | None = None) -> None:
        k = self._kinds
        clean = approval.model_copy(update={
            "summary": redact(approval.summary, k),
            "call": approval.call.model_copy(update={"args": redact_value(approval.call.args, k)}),
        })
        self._db.save_approval(clean, decided_at)
        self._logger.info(
            "approval=%s task=%s tool=%s status=%s summary=%r",
            clean.id[:8], clean.task_id[:8], clean.call.tool, clean.status, clean.summary[:300],
        )

    def close(self) -> None:
        """Release the log file (Windows keeps open files locked)."""
        if self._handler is not None:
            self._logger.removeHandler(self._handler)
            self._handler.close()
            self._handler = None
