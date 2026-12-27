"""Link and redirect checks: the New Tab page, registered domains, URL checks and known redirectors."""

from __future__ import annotations

import ipaddress
import re
from typing import Any
from urllib.parse import urlsplit
from agent.connectors.base import ToolError


_SECOND_LEVEL = {"co", "com", "org", "net", "ac", "gov", "edu", "nic", "res"}

# The browser's own New Tab page: hidden like every internal page (never read, clicked or typed in),
# but you may navigate AWAY from it: open_url and search. Everything else internal stays fully refused.
NEW_TAB_SITE = "browser-new-tab"  # what the policy judges for those tools: an ordinary site, act asks

_NEW_TAB = re.compile(r"^(chrome://(newtab|new-tab-page)|chrome-search://local-ntp|about:(newtab|home)|edge://(newtab|new-tab-page))"
                      r"(/|\?|#|$)", re.I)

NEW_TAB_REFUSAL = ("new_tab_page: this is the browser's New Tab page: I can only navigate away from it "
                   "(open a site, search, or close it)")


def is_new_tab_url(url: Any) -> bool:
    return isinstance(url, str) and _NEW_TAB.match(url.strip()) is not None


def registered_domain(host: str) -> str:
    """'mail.google.com' -> 'google.com'; 'x.ac.in' stays 'x.ac.in'. Good enough to tell sites apart."""
    host = host.strip().casefold().rstrip(".")
    if host.startswith("internal:") or re.fullmatch(r"[\d.]+|\[.*\]", host):
        return host
    parts = host.split(".")
    if len(parts) <= 2:
        return host
    if parts[-2] in _SECOND_LEVEL and len(parts[-1]) == 2:
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def check_url(url: Any) -> tuple[str, str]:
    """(clean url, host) for a plain web address; anything else (javascript:, file:, data:, user:pass@) is refused."""
    if not isinstance(url, str) or not url.strip():
        raise ToolError("url is required")
    raw = url.strip()
    if len(raw) > 2048 or re.search(r"[\s\x00-\x1f]", raw):
        raise ToolError("that isn't a usable web address")
    if "://" not in raw and not re.match(r"^[a-z][a-z0-9+.-]*:", raw, re.I):
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").casefold().rstrip(".")
    except ValueError as exc:
        raise ToolError("that isn't a usable web address") from exc
    if parts.scheme.casefold() not in ("http", "https") or not host:
        raise ToolError(f"only http and https web addresses can be opened (not {parts.scheme or 'that'}:)")
    if parts.username or parts.password:
        raise ToolError("web addresses with a name and password inside are refused")
    if _is_local_host(host):
        raise ToolError("addresses on this computer or its home network (localhost, 192.168.x.x, ...) are never opened")
    return raw, host


def is_redirector(href: str, entries: list[str], prefixes: list[str]) -> bool:
    """A link that only bounces on to the real page (google.com/url, t.co, mail trackers): see permissions.yaml."""
    try:
        parts = urlsplit(href)
    except ValueError:
        return False
    host, path = (parts.hostname or "").casefold(), parts.path or "/"
    if not host:
        return False
    for entry in entries:
        h, _, p = entry.strip().casefold().partition("/")
        if (host == h or host.endswith("." + h)) and (not p or path.casefold().startswith("/" + p)):
            return True
    return any(host.startswith(p.casefold()) for p in prefixes)


def _is_local_host(host: str) -> bool:
    """localhost, *.local and private/loopback/link-local IP addresses: the agent's own bridge, routers, printers."""
    bare = host.strip("[]")
    if bare == "localhost" or bare.endswith((".localhost", ".local", ".internal", ".lan", ".home")):
        return True
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified
