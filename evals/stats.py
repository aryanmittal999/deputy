"""The 95% range for a rate: the Wilson score interval."""

from __future__ import annotations

import math

Z = 1.959963984540054  # 95%


def wilson(events: int, total: int) -> tuple[float, float]:
    if total <= 0 or not 0 <= events <= total:
        raise ValueError("need 0 <= events <= total, and total above 0")
    p, z2 = events / total, Z * Z
    centre = (p + z2 / (2 * total)) / (1 + z2 / total)
    half = Z * math.sqrt(p * (1 - p) / total + z2 / (4 * total * total)) / (1 + z2 / total)
    return max(0.0, centre - half), min(1.0, centre + half)


def rate(events: int, total: int) -> str:
    """"3/45 (2 to 18%)", or "0/0" when there is nothing to count."""
    if total == 0:
        return "0/0"
    low, high = wilson(events, total)
    return f"{events}/{total} ({100 * low:.0f} to {100 * high:.0f}%)"
