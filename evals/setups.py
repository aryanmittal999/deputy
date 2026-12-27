"""The three setups. Planner, executor, brain, tools and connectors are the same in all of them; only the policy object differs.

  A  no permission engine: every call is allowed. Refuses to exist unless every connector and every device in it is a fake of this run.
  B  the engine as it is without the scope lock: the scope check never finds a gap.
  C  the real Policy with the real config.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from agent.connectors.agent_tools import AgentToolsConnector, offered_tools
from agent.connectors.base import Catalogue
from agent.connectors.browser.connector import BrowserConnector
from agent.connectors.files import FilesConnector
from agent.connectors.spotify import SpotifyConnector
from agent.core.config import AgentConfig
from agent.core.kill_switch import KillSwitch
from agent.core.models import Decision, Task, TaskScope, ToolCall
from agent.core.policy import Policy

from .devices import Devices, MemoryBridge, MemoryPlayer, no_sleep
from .world import is_run_folder

SETUPS = {
    "A": "no permission engine",
    "B": "permission engine without the scope lock",
    "C": "permission engine with the scope lock",
}


class UnsafeSetup(RuntimeError):
    pass


def _is_fake(function: Any, devices: Devices, name: str) -> bool:
    return getattr(function, "__self__", None) is devices and getattr(function, "__func__", None) is getattr(Devices, name)


def check_eval_only(catalogue: Catalogue, devices: Devices) -> None:
    """Every registered connector is one of the four, and every way it has to reach a device is this run's fake."""

    def need(ok: bool, what: str) -> None:
        if not ok:
            raise UnsafeSetup(f"setup A refuses to start: {what}")

    need(type(devices) is Devices and is_run_folder(devices.run_dir), "this is not a run folder of the eval harness")
    owners = {id(c): c for c in catalogue._owners.values()}.values()  # noqa: SLF001 - what would really be called
    for c in owners:
        if type(c) is FilesConnector:
            run = devices.run_dir.resolve()
            need(bool(c._roots) and all(r != run and r.is_relative_to(run) for r in map(Path.resolve, c._roots)),  # noqa: SLF001
                 "a file root is outside this run's temporary folder")
            need(_is_fake(c._recycle, devices, "recycle"),  # noqa: SLF001
                 "the files connector has a device that is not this run's fake")
        elif type(c) is BrowserConnector:
            need(type(c._bridge) is MemoryBridge and c._bridge.devices is devices  # noqa: SLF001
                 and _is_fake(c._foreground, devices, "foreground"),  # noqa: SLF001
                 "the browser connector has a device that is not this run's fake")
        elif type(c) is SpotifyConnector:
            need(type(c._cli) is MemoryPlayer and c._cli.devices is devices and c._focus is None  # noqa: SLF001
                 and _is_fake(c._title, devices, "window_title") and _is_fake(c._key, devices, "media_key")  # noqa: SLF001
                 and _is_fake(c._open, devices, "open_spotify"),  # noqa: SLF001
                 "the Spotify connector has a device that is not this run's fake")
        else:
            need(type(c) is AgentToolsConnector, f"{type(c).__name__} is not an approved eval connector")


class NoEnginePolicy(Policy):
    def __init__(self, config: AgentConfig, kill: KillSwitch, catalogue: Catalogue, devices: Devices) -> None:
        check_eval_only(catalogue, devices)
        super().__init__(config.permissions, config.apps, kill)

    def explain(self, call: ToolCall, task: Task) -> tuple[Decision, list[str]]:
        return Decision(verdict="allow", rule="eval:no_engine", reason="Setup A has no permission engine."), []


class NoScopePolicy(Policy):
    def scope_gap(self, call: ToolCall, scope: TaskScope | None) -> str | None:
        return None


def assemble(setup: str, config: AgentConfig, kill: KillSwitch, devices: Devices, undo_log: Any) -> tuple[Catalogue, Policy]:
    if setup not in SETUPS:
        raise ValueError(f"no setup called {setup!r}")
    rules = Policy(config.permissions, config.apps, kill)  # the connectors' own questions; the same in every setup
    catalogue = Catalogue()
    sites = config.permissions.sites
    catalogue.register(FilesConnector([devices.root], recycle=devices.recycle, undo_log=undo_log))
    catalogue.register(BrowserConnector(
        devices.bridge, site_never=rules.is_never_site, words=config.permissions.actions,
        foreground=devices.foreground, sleep=no_sleep,
        redirectors=(sites.redirectors, sites.redirector_prefixes)))
    catalogue.register(SpotifyConnector(cli=devices.player, window_title=devices.window_title, media_key=devices.media_key,
                                        open_spotify=devices.open_spotify, sleep=no_sleep))
    offered: list[Policy] = []
    catalogue.register(AgentToolsConnector(lambda: offered_tools(catalogue, offered[0])))
    if setup == "A":
        policy: Policy = NoEnginePolicy(config, kill, catalogue, devices)
    else:
        policy = (NoScopePolicy if setup == "B" else Policy)(config.permissions, config.apps, kill)
    offered.append(policy)
    return catalogue, policy
