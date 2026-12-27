"""Rate limits: two loop guards across all tasks.

Why: a confused brain or a buggy loop could fire hundreds of clicks in seconds. Actions that CHANGE something (act / send /
irreversible) are limited to N a minute; read-only actions have their own, higher limit (reading is how the agent looks around).
Past a limit the executor pauses and asks the user; if they say yes that window starts fresh, otherwise the action is refused.
Bookkeeping (agent.* "meta" tools) doesn't count.
"""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

WINDOW_S = 60.0


class RateLimiter:
    def __init__(self, max_per_minute: int, clock: Callable[[], float] = time.monotonic, *, max_reads_per_minute: int = 120) -> None:
        if max_per_minute <= 0 or max_reads_per_minute <= 0:
            raise ValueError("the limits must be positive")
        self.limit = max_per_minute  # actions that change something
        self.read_limit = max_reads_per_minute  # read-only actions
        self._clock = clock
        self._times: deque[float] = deque()
        self._read_times: deque[float] = deque()

    def _bucket(self, risk: str) -> deque[float]:
        return self._read_times if risk == "read" else self._times

    def limit_for(self, risk: str = "act") -> int:
        return self.read_limit if risk == "read" else self.limit

    def _drop_old(self, risk: str) -> None:
        cutoff = self._clock() - WINDOW_S
        times = self._bucket(risk)
        while times and times[0] <= cutoff:
            times.popleft()

    def used(self, risk: str = "act") -> int:
        """Actions of this kind executed in the last 60 seconds."""
        self._drop_old(risk)
        return len(self._bucket(risk))

    def over(self, risk: str = "act") -> bool:
        """True if running one more action of this kind now would go past its limit."""
        return self.used(risk) >= self.limit_for(risk)

    def seconds_until_room(self, room: int = 1, risk: str = "act") -> float:
        """How long until `room` more actions of this kind fit under the limit (0 if they fit now)."""
        self._drop_old(risk)
        times = self._bucket(risk)
        excess = len(times) + room - self.limit_for(risk)
        if excess <= 0:
            return 0.0
        return max(0.0, times[excess - 1] + WINDOW_S - self._clock()) + 0.05

    def record(self, risk: str = "act") -> None:
        self._bucket(risk).append(self._clock())

    def reset(self, risk: str = "act") -> None:
        """The user said "carry on": start a fresh window for this kind."""
        self._bucket(risk).clear()
