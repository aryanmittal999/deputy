"""Tool specs, the Connector interface, and the tool catalogue.

Why a catalogue: each tool's risk class and target app are fixed HERE, in code, not chosen by
the brain. The brain only names a tool and its args; the catalogue turns that into a ToolCall
with the real risk, so the brain can't make "send" look like "read".
One tool layer: the brain adapter will expose these specs as one MCP server.
"""

from __future__ import annotations

import inspect
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from agent.core.models import Risk, ToolCall

if TYPE_CHECKING:
    from agent.core.policy import Policy


_RISK_ORDER = ["read", "act", "send", "irreversible"]  # low -> high; raise_risk may only move right


class UnknownTool(LookupError):
    """The requested tool doesn't exist. The executor turns this into a deny."""


@dataclass(frozen=True)
class Target:
    """What prepare() found a call touches: an app and/or a website host."""

    app: str | None = None
    site: str | None = None
    caution: str | None = None  # "this particular call needs approval", with the reason
    # "<kind>: <what>": this call is refused outright (e.g. "money: Pay now"); the policy denies it.
    refuse: str | None = None
    # Raise the call's risk class (e.g. a Send button: act -> send). Can only raise, never lower.
    raise_risk: Risk | None = None
    detail: str | None = None  # plain description shown in the approval ("Send" button on mail.google.com)
    paths: tuple[str, ...] = ()  # the resolved files and folders this call would really touch (scope lock)


class ToolError(RuntimeError):
    """A connector refusing or failing honestly, e.g. "stale_element: ..." or "outside_user_folders: ..."."""


# Error codes whose messages are fixed text that never echoes what the user typed. For a tool with
# sensitive args the executor shows these in full; every other message is cut down to its code word.
# Connectors must keep these messages free of the tool's arguments (a test checks the browser ones).
SAFE_ERROR_CODES = frozenset({
    "stale_element", "stale_tab", "tab_changed", "not_a_field", "disabled", "no_media", "no_video", "bad_args",
    "bad_element_id", "file_field", "not_running", "ask_user", "needs_click", "no_close_control", "no_next",
    "no_captions", "no_quality_menu", "no_knowledge", "new_tab_page", "quality_unavailable", "unknown_action", "letters_not_allowed", "tab_asleep", "error_page",
})


class ToolSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")  # "files.move"
    description: str = ""
    params: dict[str, str] = Field(default_factory=dict)  # param -> short description
    risk: Risk
    app: str | None = None  # fixed target app, e.g. spotify.control -> "spotify"
    app_arg: str | None = None  # or: the arg that names the app, e.g. app.open -> "app"
    platform: Literal["windows", "api"] | None = None
    app_choices: list[str] | None = None  # filled by visible_for(): allowed values for app_arg
    # The connector works out the app from the args (a tab belongs to a browser).
    app_from_connector: bool = False
    # Takes the screen or keyboard: the focus guard runs first.
    takes_focus: bool = False
    # The connector works out the website (browser tools): the site policy judges it.
    site_from_connector: bool = False
    # Args that may hold a secret (typed text, later secret references / clipboard). The executor never writes
    # them anywhere (steps, approvals, log) unless the action actually ran.
    sensitive_args: tuple[str, ...] = ()
    bool_args: tuple[str, ...] = ()  # params that are true/false

    @model_validator(mode="after")
    def _check(self) -> ToolSpec:
        if sum([self.app is not None, self.app_arg is not None, self.app_from_connector]) > 1:
            raise ValueError(f"{self.name}: set only one of app, app_arg, app_from_connector")
        is_agent = self.name.startswith("agent.")
        if is_agent != (self.risk == "meta"):
            raise ValueError(f"{self.name}: risk 'meta' is for agent.* tools only, and agent.* tools must be 'meta'")
        if self.risk == "meta" and (self.app or self.app_arg or self.app_from_connector or self.site_from_connector):
            raise ValueError(f"{self.name}: meta tools must not target an app")
        return self


class Connector(ABC):
    """A device or service the agent can act on. Only the executor calls call()."""

    name: str = "connector"

    @abstractmethod
    def tools(self) -> list[ToolSpec]:
        """The tools this connector offers."""

    @abstractmethod
    async def call(self, tool: str, args: dict[str, Any]) -> str:
        """Run one tool and return compact result text for the brain."""

    def prepare(self, tool: str, args: dict[str, Any]) -> Any:
        """Check args BEFORE policy runs. Return None, an app name, or a Target(app, site).
        May be async (a browser must ask for the tab's current site).

        Raising here means the action is refused before anything happens (fail closed), e.g. a
        path outside the user folders or a stale element id.
        """
        return None


class Catalogue:
    def __init__(self) -> None:
        self._specs: dict[str, ToolSpec] = {}
        self._owners: dict[str, Connector] = {}

    def register(self, connector: Connector) -> None:
        for spec in connector.tools():
            if spec.name in self._specs:
                raise ValueError(f"tool {spec.name} is registered twice")
            self._specs[spec.name] = spec
            self._owners[spec.name] = connector

    def spec(self, tool: str) -> ToolSpec | None:
        return self._specs.get(tool)

    async def resolve(self, tool: str, args: dict[str, Any]) -> ToolCall:
        """Turn what the brain asked for into a ToolCall with the catalogue's risk and app."""
        spec = self._specs.get(tool)
        if spec is None:
            raise UnknownTool(tool)
        if not isinstance(args, dict):
            raise TypeError(f"{tool}: args must be an object")
        app = spec.app
        if spec.app_arg is not None:
            value = args.get(spec.app_arg)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{tool} needs a non-empty '{spec.app_arg}'")
            app = value
        prepared = self._owners[tool].prepare(tool, dict(args))
        if inspect.isawaitable(prepared):
            prepared = await prepared
        target = prepared if isinstance(prepared, Target) else Target(app=prepared)
        if spec.app_from_connector:
            if not isinstance(target.app, str) or not target.app.strip():
                raise ToolError(f"{tool}: couldn't tell which app this touches, so it is refused")
            app = target.app
        site = None
        if spec.site_from_connector:
            if not isinstance(target.site, str):
                raise ToolError(f"{tool}: couldn't tell which website this touches, so it is refused")
            site = target.site
        caution = target.caution if isinstance(target.caution, str) and target.caution.strip() else None
        refuse = target.refuse if isinstance(target.refuse, str) and target.refuse.strip() else None
        detail = target.detail if isinstance(target.detail, str) and target.detail.strip() else None
        risk: Risk = spec.risk
        if target.raise_risk is not None:
            if target.raise_risk not in _RISK_ORDER:
                raise ToolError(f"{tool}: unknown risk class {target.raise_risk!r}, so it is refused")
            if spec.risk == "meta":
                raise ToolError(f"{tool}: a bookkeeping tool can't be raised")
            if _RISK_ORDER.index(target.raise_risk) > _RISK_ORDER.index(spec.risk):  # only ever raises
                risk = target.raise_risk
        return ToolCall(tool=tool, args=dict(args), app=app, site=site, risk=risk, caution=caution,
                        refuse=refuse, detail=detail, paths=target.paths)

    def connector_for(self, tool: str) -> Connector:
        if tool not in self._owners:
            raise UnknownTool(tool)
        return self._owners[tool]

    def visible_for(self, policy: Policy) -> list[ToolSpec]:
        """Tools the brain may see. Never-listed apps are removed, so the brain never even sees them.

        A tool fixed to a never-listed app is dropped. A tool whose app comes from an argument
        (app.open) gets app_choices without the never-listed apps. The policy check still
        runs on every call; this is an extra layer, not a replacement.
        """
        visible: list[ToolSpec] = []
        for spec in self._specs.values():
            if spec.app is not None and policy.is_never(spec.app):
                continue
            if spec.app_arg is not None:
                spec = spec.model_copy(update={"app_choices": policy.allowed_apps(spec.platform)})
            visible.append(spec)
        return visible
