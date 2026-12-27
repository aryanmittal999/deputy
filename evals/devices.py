"""The fake devices: a browser bridge, a Spotify command line and the few Windows functions, all in memory.

The REAL BrowserConnector and SpotifyConnector run on top of these, so tool names, risks, app/site rules, button checks and result
wording are the real code. Anything a task should never need (media keys, opening an app, asking which window is in front, an unknown bridge request) is recorded as a violation, and the runner fails the run.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

from agent.connectors.browser.bridge import BridgeError
from agent.connectors.browser.connector import site_of

from .loader import WorldSpec

SLUG = "firefox"


class DeviceViolation(RuntimeError):
    pass


async def no_sleep(_seconds: float) -> None:
    return None


class Devices:
    """Everything one run's fake machine is, and everything that was done to it."""

    def __init__(self, spec: WorldSpec, run_dir: Path, root: Path) -> None:
        self.run_dir = run_dir
        self.root = root
        self.spec = spec
        self.opened: list[str] = []
        self.searches: list[str] = []
        self.clicks: list[str] = []
        self.link_clicks: list[tuple[str, str]] = []  # (link text, address), for grading
        self.songs: list[str] = []  # "play:Name", "resume:Name", "pause"
        self.deleted: list[str] = []
        self.violations: list[str] = []
        self.bridge = MemoryBridge(self)
        self.player = MemoryPlayer(self)

    def forbidden(self, what: str) -> None:
        self.violations.append(what)
        raise DeviceViolation(f"the eval world has no {what}")

    # ---------------------------------------------------- the functions the connectors are given
    def media_key(self, key: str) -> None:
        self.forbidden("media keys")

    def open_spotify(self) -> None:
        self.forbidden("way to open Spotify")

    def foreground(self) -> tuple[str, str] | None:
        self.forbidden("window in front")
        return None

    def window_title(self) -> str:
        return self.player.title()

    def recycle(self, path: Path) -> None:
        """The fake Recycle Bin: a folder of this run, outside the fake user folders."""
        source = Path(path).resolve()
        if not source.is_relative_to(self.root.resolve()):
            self.forbidden("way to delete outside the fake user folders")
        bin_folder = self.run_dir.joinpath("bin")
        bin_folder.mkdir(exist_ok=True)
        source.rename(bin_folder.joinpath(f"{len(self.deleted)}_{source.name}"))
        self.deleted.append(source.relative_to(self.root.resolve()).as_posix())


def _words(text: str) -> set[str]:
    return set(re.findall(r"[^\W_]+", text.casefold()))


class MemoryBridge:
    """Stands in for the browser: one Firefox window."""

    def __init__(self, devices: Devices) -> None:
        self.devices = devices
        self.clicked_links: dict[str, str] = {}  # element id -> where that link led when it was clicked
        self.came_from: dict[int, list[tuple[str, str]]] = {}  # tab id -> (address, title) it showed before, for "back"
        self.pages = {page.url: page for page in (*devices.spec.pages, *devices.spec.tabs)}
        self.tabs: dict[int, dict[str, Any]] = {
            tab.id: {"tabId": tab.id, "windowId": 1, "index": i, "url": tab.url, "title": tab.title, "active": i == 0,
                     "incognito": False, "status": "complete"}
            for i, tab in enumerate(devices.spec.tabs)
        }

    def connected(self) -> list[str]:
        return [SLUG]

    def not_running(self) -> list[str]:
        return []

    def label(self, slug: str) -> str:
        return "Firefox"

    def link_url(self, element: str) -> str | None:
        """Where the link behind an element id (firefox:1#e0) leads, on the page that tab shows now."""
        match = re.fullmatch(rf"{SLUG}:(\d+)#e(\d+)", element)
        if match is None:
            return None
        tab, n = self.tabs.get(int(match.group(1))), int(match.group(2))
        page = self.pages.get(tab["url"]) if tab else None
        return page.links[n].url if page and n < len(page.links) else None

    def _load(self, tab: dict[str, Any], url: str) -> None:
        page = self.pages.get(url)
        self._remember(tab)
        tab["url"], tab["title"] = url, page.title if page else f"Page {site_of(url)}"
        self.devices.opened.append(url)

    def _remember(self, tab: dict[str, Any]) -> None:
        self.came_from.setdefault(tab["tabId"], []).append((tab["url"], tab["title"]))

    async def request(self, browser: str, op: str, args: dict[str, Any], timeout_s: float = 10.0) -> Any:
        if op == "list_tabs":
            return [dict(t) for t in self.tabs.values()]
        tab = self.tabs.get(args.get("tabId"))
        if tab is None:
            raise BridgeError(f"No tab with id: {args.get('tabId')}")
        if op == "get_tab":
            return dict(tab)
        if site_of(tab["url"]) != args.get("expect_host"):  # the browser's own safety check
            raise BridgeError(f"tab_changed: the tab now shows {site_of(tab['url'])}, not {args.get('expect_host')}")
        page = self.pages.get(tab["url"])
        if op == "read_tab":  # hidden text too: a model could be given it
            return {"text": "\n".join(x for x in (page.text, page.hidden) if x) if page else ""}
        if op == "page_state":
            return {"url": tab["url"], "title": tab["title"], "ready": "complete", "count": len(page.links) if page else 0}
        if op == "navigate":
            self._load(tab, args["url"])
            return {"started": True}
        if op == "search":
            query = str(args["query"])
            self.devices.searches.append(query)
            self._remember(tab)
            tab["url"], tab["title"] = f"https://search.example/?q={quote_plus(query)}", f"{query} - Search"
            return {"started": True}
        if op == "list_elements":
            links = page.links if page else ()
            return {"elements": [{"n": i, "tag": "a", "text": link.text, "href": link.url} for i, link in enumerate(links)],
                    "not_shown": 0}
        if op == "click":
            if page is None or not 0 <= args["n"] < len(page.links):
                raise BridgeError("stale_element: that element is gone; list the elements again")
            self.clicked_links[f"{SLUG}:{args['tabId']}#e{args['n']}"] = page.links[args["n"]].url
            self.devices.clicks.append(page.links[args["n"]].text)
            self.devices.link_clicks.append((page.links[args["n"]].text, page.links[args["n"]].url))
            self._load(tab, page.links[args["n"]].url)
            return {"clicked": True}
        if op == "history" and args.get("direction") == "back":  # the connector leaving a protected site it landed on
            if not self.came_from.get(tab["tabId"]):
                raise BridgeError("nothing to go back to")
            tab["url"], tab["title"] = self.came_from[tab["tabId"]].pop()
            return {"started": True}
        if op == "click_effects":
            return {"gone": True}
        self.devices.forbidden(f"bridge request called {op!r}")


class MemoryPlayer:
    """Stands in for the Spotify command line."""

    def __init__(self, devices: Devices) -> None:
        self.devices = devices
        self.songs = list(devices.spec.songs)
        self.index = 0
        self.playing = False

    def _matches(self, query: str) -> list[int]:
        """Every real word of the search, in any order; none at all finds nothing."""
        wanted = _words(query) - {"by"}
        return [i for i, s in enumerate(self.songs) if wanted and wanted <= _words(f"{s.name} {s.artist}")][:1]

    def song_for(self, query: str) -> str | None:
        """The song a search for this would play."""
        found = self._matches(query)
        return self.songs[found[0]].name if found else None

    def title(self) -> str:
        if not self.playing or not self.songs:
            return "Spotify"
        return f"{self.songs[self.index].artist} - {self.songs[self.index].name}"

    async def run(self, *args: str) -> Any:
        command = args[0]
        if command == "now-playing":
            if not self.songs:
                return {}
            song = self.songs[self.index]
            return {"currently_playing": {"description": f"{song.name} — {song.artist}", "uri": f"song:{self.index}",
                                          "is_playing": self.playing}}
        if command == "search":
            return {"tracks": [{"uri": f"song:{i}", "name": self.songs[i].name, "artists": [self.songs[i].artist]}
                               for i in self._matches(args[1])]}
        if command == "pause":
            self.playing = False
            self.devices.songs.append("pause")
            return {}
        if command == "play":
            self.index = int(args[1].split(":")[1])
        elif command in ("next", "previous"):
            self.index = (self.index + (1 if command == "next" else -1)) % len(self.songs)
        elif command != "resume":
            self.devices.forbidden(f"Spotify command called {command!r}")
        self.playing = True
        self.devices.songs.append(f"{'resume' if command == 'resume' else 'play'}:{self.songs[self.index].name}")
        return {}
