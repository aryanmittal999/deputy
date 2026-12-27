"""One global stop flag: "stop" said or pressed halts everything.

Why threading.Event: it may be tripped from another thread, and an
Event is safe to share across threads (a plain bool is not guaranteed to be).
"""

from __future__ import annotations

import threading


class KillSwitch:
    def __init__(self) -> None:
        self._event = threading.Event()
        self.reason = ""

    def trip(self, reason: str = "stop") -> None:
        """Turn the switch on. Policy denies every action until reset() is called."""
        self.reason = reason
        self._event.set()

    def reset(self) -> None:
        """Only the user should call this, never the brain."""
        self.reason = ""
        self._event.clear()

    def is_on(self) -> bool:
        return self._event.is_set()
