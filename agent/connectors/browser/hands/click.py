"""Click for the browser hands, and the check of what the click changed."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit
from agent.connectors.base import ToolError
from ..classify import classify, label_of

from .constants import DELETE_SETTLE_S
from .links import is_redirector, registered_domain
from .reports import _delete_report, _site


class ClickMixin:
    """Clicking for the hands; part of HandsMixin."""

    async def _click(self, browser: str, tab_id: int, n: int, expected: str) -> str:
        tab_key = f"{browser}:{tab_id}"
        el = self._need_cache(tab_key)["els"].get(n)
        if el is None:
            raise ToolError("stale_element: that element isn't in the latest list")
        before_ids = await self._before_ids(browser)
        before = await self._snapshot(browser, tab_id, expected)
        label = label_of(el)
        kind = classify(el, expected, self._words)  # type: ignore[attr-defined]
        await self._op(browser, "click", {"tabId": tab_id, "expect_host": expected, "n": n,
                                                "expect_label": str(el.get("text") or el.get("label") or
                                                                    el.get("placeholder") or el.get("name") or "")})
        allowed: set[str] | None = {registered_domain(expected)}
        if el.get("href"):
            href = str(el["href"])
            if is_redirector(href, *self._redirectors):  # type: ignore[attr-defined]
                allowed = None  # judged by where it finally lands (a protected site is still undone)
            else:
                allowed.add(registered_domain(urlsplit(href).hostname or expected))
        notes = await self._guard(browser, tab_id, before_ids, allowed)
        try:
            after = await self._snapshot(browser, tab_id, _site(await self._tab_now(browser, tab_id)))
        except ToolError:
            after = before
        new_tabs = (await self._before_ids(browser)) - before_ids
        if before.get("url") != after.get("url"):
            self._elements.pop(tab_key, None)  # type: ignore[attr-defined]  # the page moved: old ids are stale
        changed = [k for k in ("url", "title", "count") if before.get(k) != after.get(k)]
        effects, rows = await self._click_effects(browser, tab_id, expected, wait=not (changed or new_tabs),
                                                  delete=kind.kind == "irreversible")
        report = "; ".join(notes)
        if kind.kind == "irreversible" and not any(x.startswith("redirect guard") for x in notes):
            return _delete_report(label, changed, bool(new_tabs), effects, rows, report)
        if notes and any(x.startswith("redirect guard") for x in notes):
            return f"clicked {label!r}: " + report + " (the redirect was undone; check where the user wanted to go)"
        shown = f"; {', '.join(effects)}" if effects else ""
        if changed or new_tabs:
            what = ", ".join(changed) if changed else "a new tab opened"
            return (f"verified: clicked {label!r}; the page changed ({what}); now {after.get('title')!s:.80}{shown}"
                    + (f"; {report}" if report else ""))
        if effects:  # a toggle, a menu, new items: the page changed in place
            return f"verified: clicked {label!r}{shown}" + (f"; {report}" if report else "")
        return f"NOT verified: clicked {label!r}, but nothing visible changed on the page" + (f"; {report}" if report else "")

    async def _click_effects(self, browser: str, tab_id: int, expected: str, *,
                             wait: bool, delete: bool = False) -> tuple[list[str], dict[str, Any] | None]:
        """What the click changed in the page itself (toggle state, shown/hidden items, nearby text), read for up to
        the settle window. [] if nothing, or if the page navigated away (its memory of the click is then gone).
        A delete (irreversible click) is counted in rows, and a row only leaves the list after a short animation: keep
        looking for up to DELETE_SETTLE_S until as many rows are gone as were selected (never report "none disappeared"
        from the first look)."""
        waited = 0.0
        limit = max(self._settle_s, DELETE_SETTLE_S) if delete else self._settle_s  # type: ignore[attr-defined]
        while True:
            try:
                res = await self._op(browser, "click_effects", {"tabId": tab_id, "expect_host": expected})
            except ToolError:
                return [], None
            effects = [str(e) for e in (res.get("effects") or [])] if isinstance(res, dict) else []
            rows = res.get("rows") if isinstance(res, dict) and isinstance(res.get("rows"), dict) else None
            if delete and rows and int(rows.get("before") or 0) > 0 and not res.get("gone"):
                expected_gone = int(rows.get("selected") or 0) or 1
                if int(rows["before"]) - int(rows.get("after") or 0) < expected_gone and waited < limit:
                    await self._sleep(0.5)  # type: ignore[attr-defined]
                    waited += 0.5
                    continue
                return effects, rows
            if effects or not wait or res.get("gone") or waited >= self._settle_s:  # type: ignore[attr-defined]
                return effects, rows
            await self._sleep(0.5)  # type: ignore[attr-defined]
            waited += 0.5
