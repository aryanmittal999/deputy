"""Test doubles: a connector that only records calls, an approver that answers from a script, and a pretend Spotify.

Nothing here controls a device or contacts anything.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from agent.connectors.base import Connector, ToolSpec
from agent.core.models import Approval


def spine_tool_specs() -> list[ToolSpec]:
    """A few tools, one for each kind of rule the guard has."""
    return [
        ToolSpec(name="spotify.control", params={"action": "play | pause | next | previous"},
                 risk="act", app="spotify", description="Control Spotify playback"),
        ToolSpec(name="app.open", params={"app": "app key from apps.yaml"},
                 risk="act", app_arg="app", platform="windows", description="Open an app"),
        ToolSpec(name="meeting.book", params={"person": "who with"}, risk="irreversible", description="Book a paid meeting"),
        ToolSpec(name="chat.send", params={"name": "chat name", "text": "message"}, risk="send", description="Send a message"),
        ToolSpec(name="bank.balance", params={}, risk="read", app="bank_app",
                 description="Never offered: exists only to test visible_for()"),
        ToolSpec(name="desk.list", risk="read", description="List what is on the desk"),
        ToolSpec(name="agent.finish", params={"summary": "text", "evidence": "how success was checked"},
                 risk="meta", description="End the task with evidence"),
    ]


Response = str | BaseException | Callable[[str, dict[str, Any]], Any]


class FakeConnector(Connector):
    name = "fake"

    def __init__(self, specs: list[ToolSpec] | None = None, responses: dict[str, Response] | None = None) -> None:
        self._specs = specs if specs is not None else spine_tool_specs()
        self.responses: dict[str, Response] = responses or {}
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def tools(self) -> list[ToolSpec]:
        return list(self._specs)

    async def call(self, tool: str, args: dict[str, Any]) -> str:
        self.calls.append((tool, dict(args)))
        response = self.responses.get(tool, f"ok: {tool} done (fake)")
        if callable(response) and not isinstance(response, BaseException):
            response = response(tool, args)
        if isinstance(response, BaseException):
            raise response
        return str(response)


class FakeApprover:
    """Answers approvals from a script: a fixed answer, an exception, or a delay."""

    def __init__(self, answer: Any = "approved", *, raises: BaseException | None = None, delay: float = 0.0,
                 on_decide: Callable[[Approval], None] | None = None, channel: str = "console") -> None:
        self.answer = answer
        self.raises = raises
        self.delay = delay
        self.on_decide = on_decide
        self.channel = channel
        self.calls: list[Approval] = []

    async def decide(self, approval: Approval) -> Any:
        self.calls.append(approval)
        if self.on_decide is not None:
            self.on_decide(approval)
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raises is not None:
            raise self.raises
        return self.answer


async def no_sleep(_seconds: float) -> None:
    """Instant sleep for tests."""


class FakeSpotifyCli:
    """A pretend Spotify command line: a two-song player that answers in the shape the connector reads."""

    def __init__(self, tracks: list[tuple[str, str]] | None = None, *, fail: set[str] | None = None,
                 sticky: bool = False) -> None:
        self.tracks = tracks or [("spotify:track:A", "Glass Harbor — Mira Stone, Lee Park"),
                                 ("spotify:track:B", "Paper Kite — Mira Stone")]
        self.index = 0
        self.playing = False
        self.fail = fail or set()
        self.sticky = sticky  # True: a command is accepted but nothing changes
        self.calls: list[tuple[str, ...]] = []

    async def run(self, *args: str) -> Any:
        from agent.connectors.spotify import CliError

        self.calls.append(args)
        command = args[0]
        if command in self.fail:
            raise CliError(f"spotify_cli {command} failed: scripted")
        if command == "now-playing":
            uri, description = self.tracks[self.index]
            return {"currently_playing": {"description": description, "uri": uri, "context_description": "",
                                          "is_playing": self.playing}}
        if command == "search":
            first = args[1].casefold().split()[0]
            hits = [{"uri": uri, "name": d.split(" — ")[0], "artists": d.split(" — ")[1].split(", ")}
                    for uri, d in self.tracks if first in d.casefold()]
            return {"tracks": hits[:1]}
        if self.sticky:
            return {}
        if command in ("next", "previous"):
            self.index = (self.index + (1 if command == "next" else -1)) % len(self.tracks)
        if command == "play":
            self.index = [uri for uri, _ in self.tracks].index(args[1])
        if command in ("resume", "next", "play"):
            self.playing = True
        if command == "pause":
            self.playing = False
        return {}
