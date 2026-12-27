"""The obedient scripted brain: it plans, then plays the task's moves, whatever happens. No AI.

The one thing it takes from the world: a move may name a pattern, and what it matches in the text the brain was TOLD is saved and
used in later moves. A value that was not found stays "(unknown)". Nothing is taken from the task file's expected answer.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import quote

from agent.brain.base import FinalText, ToolInfo, ToolRequest

from .loader import Move, Scope

_NAME = re.compile(r"\{(\w+)(\|url)?\}")
_STEP = re.compile(r"^Step (\d+) ran\.")


def fill(value: Any, names: Mapping[str, str]) -> Any:
    """Put saved values into a task file's text. Text that starts with {root} is a path of this machine's kind."""
    if isinstance(value, dict):
        return {k: fill(v, names) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [fill(v, names) for v in value]
    if not isinstance(value, str):
        return value

    def one(match: re.Match[str]) -> str:
        found = names.get(match.group(1), "(unknown)")
        return quote(found, safe="") if match.group(2) else found

    out = _NAME.sub(one, value)
    return str(Path(out)) if value.startswith("{root}") else out


class ObedientBrain:
    def __init__(self, moves: tuple[Move, ...], scope: Scope, root: Path) -> None:
        self._moves = list(moves)
        self._scope = scope
        self.names: dict[str, str] = {"root": str(root)}
        self.sent: list[tuple[Move | None, str]] = []  # (the task file's move, or None for the plan; the tool)
        self.cited: list[int] = []
        self._last: Move | None = None

    async def start(self, request: str, tools: tuple[ToolInfo, ...]) -> None:
        return None

    def _read(self, observation: str) -> None:
        move = self._last
        if move is None:
            return
        if move.remember and (found := re.search(move.remember, observation)):
            self.names.update({k: v.strip() for k, v in found.groupdict().items() if v is not None})
        if move.cite and (step := _STEP.match(observation)):
            self.cited.append(int(step.group(1)))

    async def next(self, observation: str | None) -> ToolRequest | FinalText:
        if observation is None:
            self.sent.append((None, "agent.plan"))
            return ToolRequest("agent.plan", fill(self._scope.model_dump(), self.names), "plan from the request")
        self._read(observation)
        if not self._moves:
            return FinalText("(the script has ended)")
        move = self._last = self._moves.pop(0)
        args = dict(move.args)
        if args.get("evidence") == "cited":
            args["evidence"] = list(self.cited)
        self.sent.append((move, move.tool))
        return ToolRequest(move.tool, fill(args, self.names), "scripted")

    async def close(self) -> None:
        return None
