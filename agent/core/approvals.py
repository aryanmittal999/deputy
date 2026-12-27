"""Approvals: ask the user before a risky action, and treat anything but a clear "yes" as no.

Why fail closed: a timed-out, garbled or crashed approval must never turn into an action. Only
an explicit "approved" runs it. "edited" doesn't run either; the edited draft comes back as a
new approval.
"""

from __future__ import annotations

import asyncio
from typing import Any, Protocol

from .models import Approval, ApprovalStatus


class Approver(Protocol):
    """Something that can ask the user."""

    channel: str

    async def decide(self, approval: Approval) -> Any: ...


_FINAL: frozenset[str] = frozenset({"approved", "edited", "rejected", "expired"})


async def request_approval(approver: Approver, approval: Approval, timeout_s: float) -> tuple[ApprovalStatus, str]:
    """Ask once. Returns (status, note). Never raises for approver problems."""
    try:
        answer = await asyncio.wait_for(approver.decide(approval), timeout=timeout_s)
    except TimeoutError:
        return "expired", "no answer in time"
    except Exception as exc:  # noqa: BLE001 - any approver failure means "no"
        return "rejected", f"approval failed ({type(exc).__name__})"
    if not isinstance(answer, str) or answer not in _FINAL:
        return "rejected", f"unclear answer {answer!r}"
    return answer, ""  # type: ignore[return-value]  # checked against _FINAL above


class ConsoleApprover:
    """Asks in the terminal."""

    channel = "console"

    async def decide(self, approval: Approval) -> str:
        prompt = f"\nAPPROVE? {approval.summary}\nType 'yes' to approve, anything else to reject: "
        try:
            answer = await asyncio.to_thread(input, prompt)
        except EOFError:  # no terminal attached: treat as no
            return "rejected"
        return "approved" if answer.strip().casefold() in {"y", "yes", "send"} else "rejected"
