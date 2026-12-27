"""A brain that plays a fixed script. No AI. It records everything it was given, so tests can check what a brain sees."""

from __future__ import annotations

import inspect
from collections.abc import Iterable
from typing import Any

from .base import FinalText, ToolInfo


class ScriptedBrain:
    """Each entry is a move, or a function of the last observation that returns one (it may be async)."""

    def __init__(self, moves: Iterable[Any]) -> None:
        self._moves = list(moves)
        self.request: str | None = None
        self.tools: tuple[ToolInfo, ...] = ()
        self.observations: list[str | None] = []
        self.started = 0
        self.closed = 0

    async def start(self, request: str, tools: tuple[ToolInfo, ...]) -> None:
        self.started += 1
        self.request, self.tools = request, tools

    async def next(self, observation: str | None) -> Any:
        self.observations.append(observation)
        if not self._moves:
            return FinalText("(the script has ended)")
        move = self._moves.pop(0)
        if callable(move):
            move = move(observation)
        if inspect.isawaitable(move):
            move = await move
        return move

    async def close(self) -> None:
        self.closed += 1
