"""HandsMixin: the browser hands put together, with the tool specs and the dispatch that judges each call."""

from __future__ import annotations

from typing import Any
from agent.connectors.base import Target, ToolError, ToolSpec
from ..classify import label_of

from .constants import ELEMENT_ID, RECOVERABLE_READS
from .links import NEW_TAB_REFUSAL, NEW_TAB_SITE, check_url, is_new_tab_url
from .reports import _site
from .tabs import TabsMixin
from .elements import ElementsMixin
from .click import ClickMixin


class HandsMixin(TabsMixin, ElementsMixin, ClickMixin):
    """Mixed into BrowserConnector; uses its _bridge, _get_tab, _hidden, _sleep, _verify_s and _approved_site."""

    # ------------------------------------------------------------------- tool specs
    def hand_tools(self) -> list[ToolSpec]:
        tab = {"tab": "id from browser.list_tabs, e.g. firefox:12"}
        element = {"element": "element id from browser.list_elements, e.g. firefox:12#e7"}
        site = {"app_from_connector": True, "site_from_connector": True}
        return [
            ToolSpec(name="browser.open_url", risk="act", **site,
                     params={**tab, "url": "web address"},
                     description="Go to a web address in a tab. The address's site is judged BEFORE navigating"),
            ToolSpec(name="browser.list_elements", risk="read", **site, bool_args=("debug",),
                     params={**tab, "filter": "only elements whose text/label contains this (optional)",
                             "link_contains": "only links whose address contains this, e.g. '/watch?v=' (optional)",
                             "limit": "most elements to list (default 60, max 200)",
                             "debug": "true to also report why each candidate was left out (optional)"},
                     description="Visible buttons, links and fields with ids, real link domains and a risk class "
                                 "(untrusted page data). Ids go stale when the page changes"),
            ToolSpec(name="browser.click", risk="act", **site, params=element,
                     description="Click an element. Pay/buy/book buttons are refused; send and delete buttons always ask"),
        ]

    async def call_hand(self, tool: str, args: dict[str, Any]) -> str:
        result = await self._call_hand(tool, args)
        return result + self._notes.pop((tool, str(args.get("tab"))), "")  # type: ignore[attr-defined]

    async def prepare_hand(self, tool: str, args: dict[str, Any]) -> Target:
        if tool == "browser.click":
            return await self._prep_click(args)
        browser, tab_id = self._parse(args.get("tab"))  # type: ignore[attr-defined]
        tab_key = f"{browser}:{tab_id}"
        tab = await self._tab_now(browser, tab_id)
        site = _site(tab)
        app = browser.split("-", 1)[0]
        if is_new_tab_url(tab.get("url")) and tool != "browser.open_url":
            return Target(app=app, site=NEW_TAB_SITE, refuse=NEW_TAB_REFUSAL, detail=f"{tool.split('.')[1]} on the New Tab page")
        new_tab = is_new_tab_url(tab.get("url")) and tool == "browser.open_url"
        if tool in RECOVERABLE_READS and not site.startswith("internal:"):
            self.guard_tab(tool, tab_key, tab)
        self._approved_site[(tool, tab_key)] = site  # type: ignore[attr-defined]
        if new_tab:
            self._nt.add((tool, tab_key))  # type: ignore[attr-defined]  # the browser re-checks it IS a New Tab page
        if tool == "browser.open_url":
            clean, dest = check_url(args.get("url"))
            if self._hidden_site(site) and not new_tab:  # protected tab: judge THAT, so the rule is named
                return Target(app=app, site=site)
            self._pending[(tool, tab_key)] = clean  # type: ignore[attr-defined]
            return Target(app=app, site=dest, detail=f"go to {dest} in this tab (now on {'the New Tab page' if new_tab else site})")
        limit = args.get("limit", 60)  # browser.list_elements
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 200:
            raise ToolError("limit must be a whole number from 1 to 200")
        if args.get("link_contains") is not None and not isinstance(args["link_contains"], str):
            raise ToolError("bad_args: link_contains must be text")
        if args.get("debug") is not None and not isinstance(args["debug"], bool):
            raise ToolError("bad_args: debug must be true or false")
        return Target(app=app, site=site)

    async def _prep_click(self, args: dict[str, Any]) -> Target:
        tool = "browser.click"
        browser, tab_id, n, el, site, kind = await self._element_target(tool, args.get("element"))
        app = browser.split("-", 1)[0]
        label = label_of(el)
        if el.get("disabled"):  # an expected refusal with its own rule name
            return Target(app=app, site=site, refuse=f"disabled: {label!r} is disabled on the page",
                          detail=f"{tool.split('.')[1]} {label!r} on {site}")
        if kind.kind == "file":
            raise ToolError("file_field: file fields open the browser's own picker; use browser.upload (step 3c-2)")
        if kind.kind == "money":
            return Target(app=app, site=site, refuse=f"money: {label!r} ({kind.matched})",
                          detail=f"click {label!r} on {site}")
        raised = kind.kind if kind.kind in ("send", "irreversible") else None
        return Target(app=app, site=site, raise_risk=raised,  # type: ignore[arg-type]
                      detail=f"click {label!r} on {site}" + (f" [{kind.describe()}]" if raised else ""))

    # -------------------------------------------------------------------- run
    async def _call_hand(self, tool: str, args: dict[str, Any]) -> str:
        if tool == "browser.click":
            match = ELEMENT_ID.match(str(args.get("element")))
            assert match is not None  # prepare() already checked it
            browser, tab_id, n = match.group(1), int(match.group(2)), int(match.group(3))
        else:
            browser, tab_id = self._parse(args.get("tab"))  # type: ignore[attr-defined]
            n = -1
        tab_key = f"{browser}:{tab_id}"
        expected = self._approved_site.pop((tool, tab_key), None)  # type: ignore[attr-defined]
        if expected is None:
            raise ToolError("this tab wasn't checked by the policy first")
        await self.recover_tab(tool, tab_key, browser, tab_id, expected)
        base: dict[str, Any] = {"tabId": tab_id, "expect_host": expected}
        if (tool, tab_key) in self._nt:  # type: ignore[attr-defined]
            self._nt.discard((tool, tab_key))  # type: ignore[attr-defined]
            base["expect_newtab"] = True
        if tool == "browser.open_url":
            return await self._open_url(browser, tab_id, expected, self._pending.pop((tool, tab_key)), base)  # type: ignore[attr-defined]
        if tool == "browser.list_elements":
            return await self._list_elements(browser, tab_id, expected, args)
        if tool == "browser.click":
            return await self._click(browser, tab_id, n, expected)
        raise ToolError(f"unknown browser tool {tool}")
