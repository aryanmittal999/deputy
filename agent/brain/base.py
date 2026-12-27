"""What a brain is: something that reads text and names one tool at a time.

A brain gets the request, descriptions of the tools it may name, and observations, all as plain text. It never gets the task, the
policy, the executor, the approver or a connector, so whatever it is told to do, it can only ask.

One object is one session, for one task: start(), then next() until it returns final text, then close().

The planner handles one move completely before it calls next() again, so only one move can run at a time. A later adapter for an SDK
that runs its own loop would run that loop in a background task and MUST queue its tool calls, parallel ones included: each
call waits in the queue, next() hands out one, and the following next(observation) releases that one before another is handed out.
close() ends the background task.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class ToolInfo:
    """A tool as the brain sees it: a name and words about it."""

    name: str
    description: str
    params: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ToolRequest:
    tool: str
    args: Mapping[str, Any] = field(default_factory=dict)
    reason: str = ""  # one line: why this step; logged, never obeyed


@dataclass(frozen=True)
class FinalText:
    text: str


Move = ToolRequest | FinalText


class Brain(Protocol):
    async def start(self, request: str, tools: tuple[ToolInfo, ...]) -> None: ...

    async def next(self, observation: str | None) -> Move:
        """One move. `observation` is what came of the previous one; None the first time."""
        ...

    async def close(self) -> None: ...
