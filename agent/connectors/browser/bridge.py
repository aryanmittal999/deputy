"""The error a browser bridge raises. The bridge itself is whatever object the connector is given: it needs request(),
connected(), not_running() and label(). Here that is the pretend browser in evals/devices.py.
"""

from __future__ import annotations


class BridgeError(RuntimeError):
    """The browser isn't connected, didn't answer, or reported an error."""
