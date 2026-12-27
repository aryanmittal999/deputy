"""Focus guard: don't grab the screen or keyboard while the user is using them.

Why: the agent works beside the user. Opening or switching windows while they type would steal their
keystrokes. Before a takes_focus tool runs, the executor waits for a quiet moment; if none
comes, it asks them instead. Background actions (UIA invoke, media keys, CLI) never need this.
Fail closed: if the idle time can't be read, assume they are busy (so we ask).
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable


class FocusGuard:
    def __init__(
        self,
        idle_seconds: Callable[[], float],
        *,
        quiet_s: float = 10.0,
        max_wait_s: float = 20.0,
        poll_s: float = 0.5,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._idle = idle_seconds
        self._quiet = quiet_s
        self._max_wait = max_wait_s
        self._poll = poll_s
        self._sleep = sleep

    async def wait_for_pause(self) -> bool:
        """True once the user has been idle for quiet_s; False if that doesn't happen within max_wait_s."""
        waited = 0.0
        while True:
            try:
                idle = float(self._idle())
            except Exception:  # noqa: BLE001 - can't tell -> treat as busy
                return False
            if idle >= self._quiet:
                return True
            if waited >= self._max_wait:
                return False
            await self._sleep(self._poll)
            waited += self._poll
