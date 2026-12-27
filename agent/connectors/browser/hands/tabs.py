"""Tabs for the browser hands: the bridge calls, asleep or broken tabs, navigating, and the redirect guard."""

from __future__ import annotations

import re
from typing import Any
from agent.connectors.base import ToolError
from ..bridge import BridgeError

from .constants import RECOVERABLE_READS
from .links import check_url, registered_domain
from .reports import _site


# a tab the browser put to sleep, or one showing "this site can't be reached". Read-only work
# reloads it once by itself (said in the result); everything else says so plainly and never reloads or retries.
_ERROR_TITLE = re.compile(r"(this site can.t be reached|hmm.{0,3}can.t reach this page|problem loading page|server not found|"
                          r"unable to connect|this page isn.t working|can.t connect to the server|your connection was interrupted)", re.I)

_ERROR_URL = re.compile(r"^(chrome-error://|about:(neterror|certerror|blocked))", re.I)

_PROBLEM_WORDS = {"tab_asleep": "asleep (the browser unloaded it to save memory)",
                  "error_page": "showing an error page (the site could not be reached)"}


def tab_problem(tab: dict[str, Any]) -> str | None:
    """"tab_asleep" / "error_page" / None, from what the browser says about the tab (never from page content)."""
    if tab.get("discarded") is True:
        return "tab_asleep"
    if _ERROR_URL.match(str(tab.get("url", ""))) or _ERROR_TITLE.search(str(tab.get("title", ""))):
        return "error_page"
    return None


class TabsMixin:
    """Tab handling for the hands; part of HandsMixin (uses the connector's bridge)."""

    async def _op(self, browser: str, op: str, args: dict[str, Any]) -> Any:
        try:
            return await self._bridge.request(browser, op, args)  # type: ignore[attr-defined]
        except BridgeError as exc:
            message = str(exc)
            if "needs_click" in message:
                raise ToolError("needs your click: " + message.split("needs_click:", 1)[-1].strip()) from exc
            raise ToolError(message) from exc

    async def _tab_now(self, browser: str, tab_id: int) -> dict[str, Any]:
        return await self._get_tab(browser, tab_id)  # type: ignore[attr-defined]

    def _hidden_site(self, site: str) -> bool:
        return self._hidden(site)  # type: ignore[attr-defined]

    def _need_cache(self, tab: str) -> dict[str, Any]:
        cache = self._elements.get(tab)  # type: ignore[attr-defined]
        if cache is None:
            raise ToolError(f"stale_element: no element list for {tab}; call browser.list_elements first")
        return cache

    # -------------------------------------------------------------- before policy
    def guard_tab(self, tool: str, tab_key: str, tab: dict[str, Any]) -> None:
        """At prepare time (before the policy check): mark a read-only call for a one-time reload, or refuse plainly."""
        problem = tab_problem(tab)
        if problem is None:
            return
        word = _PROBLEM_WORDS[problem]
        if tool in RECOVERABLE_READS:
            self._recover_marks[(tool, tab_key)] = problem  # type: ignore[attr-defined]
            return
        why = "I only reload by myself when a tab is just being read"
        raise ToolError(f"{problem}: this tab is {word}: reload it? ({why}; say yes and I'll open its address again with browser.open_url, "
                        "which asks you first)")

    async def recover_tab(self, tool: str, tab_key: str, browser: str, tab_id: int, expected: str) -> None:
        """Reload ONCE, wait for the load, check it is the same site, and leave a note for the result (stats counts it)."""
        problem = self._recover_marks.pop((tool, tab_key), None)  # type: ignore[attr-defined]
        if problem is None:
            return
        tab = await self._tab_now(browser, tab_id)
        if tab_problem(tab) is None:  # it woke up by itself meanwhile
            return
        await self._op(browser, "reload", {"tabId": tab_id, "expect_host": expected})
        waited = 0.0
        while True:
            await self._sleep(0.5)  # type: ignore[attr-defined]
            waited += 0.5
            tab = await self._tab_now(browser, tab_id)
            if tab.get("status", "complete") == "complete" and tab_problem(tab) is None:
                break
            if waited >= 20:
                now = tab_problem(tab) or problem
                raise ToolError(f"{now}: this tab is still {_PROBLEM_WORDS[now]} after I reloaded it once; I won't try again. "
                                "Check the connection or the address")
        if _site(tab) != expected:
            raise ToolError(f"tab_changed: after the reload the tab shows {_site(tab)}, not {expected}")
        self._notes[(tool, tab_key)] = (  # type: ignore[attr-defined]
            f"\n(recovered by itself: this tab was {_PROBLEM_WORDS[problem].split(' (')[0]}; I reloaded it once, it loaded in "
            f"{waited:.0f} s, and then I ran this)")

    # -- tabs
    async def _wait_loaded(self, browser: str, tab_id: int, before_url: str | None) -> dict[str, Any] | None:
        """Poll until the tab has loaded (and, if given, left before_url). None if it never did.

        Some web apps keep a connection open, so the tab may never say "complete". After a
        couple of seconds, a page that is on its own site with readyState interactive or complete and a title counts
        as loaded; the tab then carries `keeps_updating`."""
        waited = 0.0
        while waited < self._load_s:  # type: ignore[attr-defined]
            tab = await self._tab_now(browser, tab_id)
            url = str(tab.get("url", ""))
            if url and url != before_url and not url.startswith("about:blank"):
                if tab.get("status", "complete") == "complete":
                    return tab
                if waited >= 2.0 and tab.get("title") and await self._interactive(browser, tab_id, _site(tab)):
                    return {**tab, "keeps_updating": True}
            await self._sleep(0.5)  # type: ignore[attr-defined]
            waited += 0.5
        return None

    async def _interactive(self, browser: str, tab_id: int, site: str) -> bool:
        """The page itself says it is usable (readyState interactive or complete). Never asked on protected or
        internal pages: those are judged by where they landed, without reading them."""
        if self._hidden_site(site) or site.startswith("internal:"):
            return False
        try:
            state = await self._op(browser, "page_state", {"tabId": tab_id, "expect_host": site})
        except ToolError:
            return False
        return str(state.get("ready")) in ("interactive", "complete")

    async def _landing_report(self, browser: str, tab_id: int, asked: str, final: str, tab: dict[str, Any]) -> str:
        label = self._bridge.label(browser)  # type: ignore[attr-defined]
        tab_key = f"{browser}:{tab_id}"
        title = str(tab.get("title", ""))[:80]
        if self._hidden_site(final):
            try:
                await self._op(browser, "history", {"tabId": tab_id, "direction": "back", "expect_host": final})
                return (f"REFUSED: the page redirected to a protected site ({final}); I went back without reading it. "
                        "The user has to do this themselves")
            except ToolError as exc:
                return f"REFUSED: landed on a protected site ({final}) and couldn't undo it: {exc}. Don't use this tab"
        redirected = registered_domain(final) != registered_domain(asked)
        note = f"; redirected from {asked} to {final}" if redirected else ""
        if tab.get("keeps_updating"):
            note += " (loaded; the page keeps updating)"
        action = "navigated"
        return f"verified: {action} {tab_key} in {label}: {title} ({final}){note}"

    async def _open_url(self, browser: str, tab_id: int, expected: str, url: str, base: dict[str, Any]) -> str:
        dest = check_url(url)[1]
        before = str((await self._tab_now(browser, tab_id)).get("url", ""))
        await self._op(browser, "navigate", {**base, "url": url})
        self._elements.pop(f"{browser}:{tab_id}", None)  # type: ignore[attr-defined]
        loaded = await self._wait_loaded(browser, tab_id, before)
        if loaded is None:
            return f"NOT verified: asked {self._bridge.label(browser)} to go to {dest}, but the tab didn't finish loading in {self._load_s:g}s"  # type: ignore[attr-defined]
        return await self._landing_report(browser, tab_id, dest, _site(loaded), loaded)

    # -- touching the page
    async def _snapshot(self, browser: str, tab_id: int, expected: str) -> dict[str, Any]:
        try:
            state = await self._op(browser, "page_state", {"tabId": tab_id, "expect_host": expected})
        except ToolError:
            tab = await self._tab_now(browser, tab_id)
            state = {"url": tab.get("url"), "title": tab.get("title")}
        return {k: state.get(k) for k in ("url", "title", "count", "activeTag")}

    async def _guard(self, browser: str, tab_id: int, before_ids: set[int], allowed: set[str] | None) -> list[str]:
        """Redirect guard: after a click or Enter, close new tabs that landed somewhere unexpected and
        go back if this tab did. 'Unexpected' = a protected site, or a different site than the link's own."""
        notes: list[str] = []
        tabs: list[dict[str, Any]] = []
        for _ in range(max(1, int(self._settle_s / 0.5))):  # type: ignore[attr-defined]
            await self._sleep(0.5)  # type: ignore[attr-defined]
            tabs = await self._op(browser, "list_tabs", {})
            if any(t.get("status", "complete") != "complete" for t in tabs if t.get("tabId") not in before_ids):
                continue
            break
        for t in tabs:
            if t.get("tabId") in before_ids or t.get("incognito"):
                continue
            host = _site(t)
            off_site = allowed is not None and registered_domain(host) not in allowed
            if self._hidden_site(host) or host.startswith("internal:") or off_site:
                why = "a protected site" if self._hidden_site(host) else "somewhere the link didn't point"
                try:
                    await self._op(browser, "close_tab", {"tabId": t["tabId"], "expect_host": host})
                    notes.append(f"redirect guard: closed a new tab that opened on {host if not host.startswith('internal:') else 'a blank page'} ({why})")
                except ToolError as exc:
                    notes.append(f"redirect guard: a new tab opened on {host} ({why}) and I couldn't close it: {exc}")
            else:
                notes.append(f"opened a new tab: {t['tabId']} ({host})")
        cur = next((t for t in tabs if t.get("tabId") == tab_id), None)
        if cur is not None:
            host = _site(cur)
            off_site = allowed is not None and host != "internal:unknown" and registered_domain(host) not in allowed
            if self._hidden_site(host) or off_site:
                try:
                    await self._op(browser, "history", {"tabId": tab_id, "direction": "back", "expect_host": host})
                    notes.append(f"redirect guard: the page jumped to {host}"
                                 + (" (a protected site)" if self._hidden_site(host) else "") + "; I went back")
                except ToolError as exc:
                    notes.append(f"redirect guard: the page jumped to {host} and I couldn't go back: {exc}")
        return notes

    async def _before_ids(self, browser: str) -> set[int]:
        return {t["tabId"] for t in await self._op(browser, "list_tabs", {})}
