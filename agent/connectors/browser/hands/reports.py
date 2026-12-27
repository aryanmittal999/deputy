"""The sentences the hands report back: what a delete or an element listing did."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit
from ..classify import Classification, label_of


_RAW_COUNT = re.compile(r"^\d+ (new )?items? (gone|shown)$|^\d+ changes in the page next to it$")


def _plural(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def _delete_report(label: str, changed: list[str], new_tab: bool, effects: list[str], rows: dict[str, Any] | None,
                   notes: str) -> str:
    """The result of clicking a delete-like button, in the user's terms: rows that disappeared, matched against what
    was selected, never raw element counts. A mismatch is said loudly."""
    noun = "list row"
    where = "removed from the list"
    tail = f"; {notes}" if notes else ""
    other = [e for e in effects if not _RAW_COUNT.match(e)]  # state flips and the like are still true and useful
    extra = f"; {', '.join(other)}" if other else ""
    if rows and int(rows.get("before") or 0) > 0:
        before, after, selected = int(rows["before"]), int(rows["after"]), int(rows.get("selected") or 0)
        expected = selected if selected > 0 else 1
        gone = before - after
        approved = f"you approved: {label!r} on {_plural(expected, 'selected ' + noun)}"
        if gone == expected:
            return f"verified: clicked {label!r}; {approved}; result: {_plural(gone, noun)} {where}{extra}{tail}"
        look = "the list"
        seen = "none disappeared" if gone <= 0 else f"{_plural(gone, 'row')} disappeared"
        return (f"NOT verified: {approved}, but {seen} (expected {expected}): CHECK {look} before doing anything else{extra}{tail}")
    if changed or new_tab or effects:
        what = f" ({', '.join(changed)})" if changed else ""
        return (f"verified: clicked {label!r}; the page changed{what}; I can't count how many were removed from here: "
                f"check the result yourself{extra}{tail}")
    return f"NOT verified: clicked {label!r}, but nothing visible changed on the page{tail}"


def _site(tab: dict[str, Any]) -> str:
    from ..connector import site_of  # late import: connector imports this module

    return site_of(str(tab.get("url", "")))


def _debug_report(d: dict[str, Any]) -> str:
    """The page-side reasons for leaving elements out (list_elements debug=true). Tag, id and class only."""
    counts = d.get("dropped_by_reason") or {}
    lines = [f"[debug] {d.get('candidates', 0)} candidates, {d.get('kept', 0)} listed; left out: "
             + (", ".join(f"{k} {v}" for k, v in sorted(counts.items())) or "nothing")]
    lines += [f"[debug]   {str(x)[:140]}" for x in (d.get("dropped") or [])[:60]]
    return "\n".join(lines)


def _element_line(eid: str, e: dict[str, Any], kind: Classification) -> str:
    what = e.get("role") or e.get("tag") or "element"
    if e.get("tag") == "input" and e.get("type"):
        what = f"input:{e['type']}"
    parts = [eid, what, repr(label_of(e))]
    href = str(e.get("href") or "")
    if href:
        host = urlsplit(href).hostname or "?"
        parts.append(f"-> {host}")
    flags = []
    if kind.kind == "money":
        flags.append(f"MONEY ({kind.matched}) - refused")
    elif kind.kind in ("send", "irreversible"):
        flags.append(f"{kind.kind.upper()} ({kind.matched}) - always asks")
    elif kind.kind in ("password", "otp", "file"):
        flags.append(kind.kind.upper() + " field")
    if e.get("disabled"):
        flags.append("disabled")
    if e.get("in_overlay"):
        flags.append("in pop-up")
    if e.get("in_view") is False:
        flags.append("not in view")
    if e.get("value") and e.get("tag") in ("input", "textarea") and kind.kind not in ("password", "otp"):
        flags.append(f"value {str(e['value'])[:30]!r}")
    return " | ".join(parts + [", ".join(flags)] if flags else parts)
