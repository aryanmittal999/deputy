"""Shared names of the browser hands: element ids, the hand tools and what may be reloaded."""

from __future__ import annotations

import re


ELEMENT_ID = re.compile(r"^((?:firefox|chrome)(?:-[a-z0-9-]+)?):(\d+)#e(\d+)$")

HAND_TOOLS = frozenset({"browser.open_url", "browser.list_elements", "browser.click"})

RECOVERABLE_READS = frozenset({"browser.read_tab", "browser.list_elements"})

# A deleted row leaves a list after a short animation: a delete is re-counted for about this long.
DELETE_SETTLE_S = 2.0
