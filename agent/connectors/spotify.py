"""Spotify, driven through the app's own interface.

Route 1: a player command line that the connector is given. It has explicit
pause/resume, next/previous, search, and now-playing JSON, which is how every action is checked.
Route 2 (fallback): media keys, checked against the Spotify window title (playing shows
"Artist - Song"; paused shows just "Spotify ..."). Media keys only toggle and can reach another
media app, so they're used only when the CLI is missing or fails.
If Spotify is closed, it is opened first; that takes the screen, so the focus guard applies.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from agent.connectors.base import Connector, ToolError, ToolSpec
from agent.core.focus import FocusGuard

ACTIONS = ("play", "pause", "next", "previous")
_CLI_COMMAND = {"play": "resume", "pause": "pause", "next": "next", "previous": "previous"}
_KEY = {"play": "play_pause", "pause": "play_pause", "next": "next", "previous": "previous"}


class CliError(RuntimeError):
    pass


def title_is_paused(title: str | None) -> bool:
    """Spotify's window shows "Artist - Song" while playing, and just its name when paused."""
    return title is None or title.strip() in {"Spotify", "Spotify Premium", "Spotify Free"}


class SpotifyConnector(Connector):
    name = "spotify"

    def __init__(
        self,
        *,
        cli: Any | None,  # anything with `async run(*args)`, or None if there is none
        window_title: Callable[[], str | None],  # Spotify's window title, None if not running
        media_key: Callable[[str], None],
        open_spotify: Callable[[], None],
        focus_guard: FocusGuard | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        verify_s: float = 4.0,
        startup_s: float = 20.0,
    ) -> None:
        self._cli = cli
        self._title = window_title
        self._key = media_key
        self._open = open_spotify
        self._focus = focus_guard
        self._sleep = sleep
        self._verify_s = verify_s
        self._startup_s = startup_s

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(name="spotify.control", risk="act", app="spotify", params={"action": " | ".join(ACTIONS)},
                     description="Play, pause, next or previous on the Spotify desktop app"),
            ToolSpec(name="spotify.now_playing", risk="read", app="spotify", description="Current track and state"),
            ToolSpec(name="spotify.play", risk="act", app="spotify", params={"query": "song, artist or both"},
                     description="Search Spotify and play the best match"),
        ]

    def prepare(self, tool: str, args: dict[str, Any]) -> str | None:
        if tool == "spotify.control" and args.get("action") not in ACTIONS:
            raise ToolError(f"action must be one of {ACTIONS}")
        if tool == "spotify.play" and not str(args.get("query", "")).strip():
            raise ToolError("query is required")
        return None

    async def call(self, tool: str, args: dict[str, Any]) -> str:
        if tool == "spotify.now_playing":
            # Read-only tools never launch anything : report, don't open.
            if self._title() is None:
                return "Spotify is closed; nothing playing"
            return await self._now_playing_text()
        await self._ensure_running()
        if tool == "spotify.play":
            return await self._play_query(str(args["query"]).strip())
        return await self._control(str(args["action"]))

    # ---------------------------------------------------------------- startup
    async def _ensure_running(self) -> None:
        if self._title() is not None:
            return
        if self._focus is not None and not await self._focus.wait_for_pause():
            raise ToolError("needs_screen: Spotify is closed and the user is using the laptop; "
                            "ask them first, then call win.open_app('spotify')")
        self._open()
        waited = 0.0
        while self._title() is None:
            if waited >= self._startup_s:
                raise ToolError(f"Spotify didn't start within {self._startup_s:.0f}s")
            await self._sleep(1.0)
            waited += 1.0
        await self._sleep(2.0)  # let it finish logging in before commands

    # ------------------------------------------------------------- CLI helpers
    async def _now(self) -> dict[str, Any] | None:
        data = await self._cli.run("now-playing")
        current = data.get("currently_playing") if isinstance(data, dict) else None
        return current if isinstance(current, dict) else None

    @staticmethod
    def _describe(current: dict[str, Any] | None) -> str:
        if not current:
            return "nothing loaded"
        state = "playing" if current.get("is_playing") else "paused"
        return f"{current.get('description', '?')} ({state})"

    async def _now_playing_text(self) -> str:
        if self._cli is not None:
            try:
                current = await self._now()
                uri = f" {current.get('uri')}" if current else ""
                return self._describe(current) + uri
            except CliError:
                pass
        title = self._title()
        return "paused or idle" if title_is_paused(title) else f"{title} (playing; read from the window title)"

    async def _wait_for(self, check: Callable[[], Awaitable[bool]]) -> bool:
        waited = 0.0
        while True:
            if await check():
                return True
            if waited >= self._verify_s:
                return False
            await self._sleep(0.4)
            waited += 0.4

    # ----------------------------------------------------------------- control
    async def _control(self, action: str) -> str:
        if self._cli is not None:
            try:
                return await self._control_cli(action)
            except CliError as exc:
                fallback_note = f" (CLI failed: {exc}; used media keys)"
        else:
            fallback_note = " (no spotify_cli; used media keys)"
        return await self._control_keys(action) + fallback_note

    async def _control_cli(self, action: str) -> str:
        before = await self._now()
        before_uri = (before or {}).get("uri")
        await self._cli.run(_CLI_COMMAND[action])
        after: dict[str, Any] | None = None

        async def done() -> bool:
            nonlocal after
            after = await self._now()
            if not after:
                return False
            if action == "play":
                return bool(after.get("is_playing"))
            if action == "pause":
                return not after.get("is_playing")
            return after.get("uri") != before_uri

        verified = await self._wait_for(done)
        if verified:
            return f"verified {action}: now {self._describe(after)}"
        if action == "previous":
            return f"previous sent; still on {self._describe(after)} (Spotify restarts a song that's past its first seconds)"
        return f"NOT verified: sent {action}, but Spotify still shows {self._describe(after)}"

    async def _control_keys(self, action: str) -> str:
        before = self._title()
        paused = title_is_paused(before)
        if action == "pause" and paused:
            return "already paused"
        if action == "play" and not paused:
            return f"already playing: {before}"
        self._key(_KEY[action])

        async def done() -> bool:
            now = self._title()
            if action == "pause":
                return title_is_paused(now)
            if action == "play":
                return not title_is_paused(now)
            return now != before and not title_is_paused(now)

        if await self._wait_for(done):
            return f"verified {action}: window shows {self._title()}"
        return f"NOT verified: pressed {action}, but the Spotify window still shows {self._title()!r} (another app may have taken the key)"

    async def _play_query(self, query: str) -> str:
        if self._cli is None:
            raise ToolError("playing a search needs spotify_cli (Spotify hides its search box from UI Automation)")
        try:
            results = await self._cli.run("search", query, "--type", "track", "--limit", "1")
            tracks = results.get("tracks") or []
            if not tracks:
                return f"no Spotify track found for {query!r}"
            track = tracks[0]
            label = f"{track.get('name')} — {', '.join(track.get('artists', []))}"
            await self._cli.run("play", track["uri"])

            async def done() -> bool:
                now = await self._now()
                return bool(now and now.get("uri") == track["uri"] and now.get("is_playing"))

            if await self._wait_for(done):
                return f"verified: playing {label}"
            return f"NOT verified: asked Spotify to play {label}, but now-playing didn't change"
        except (CliError, KeyError) as exc:
            raise ToolError(f"Spotify search/play failed: {exc}") from exc
