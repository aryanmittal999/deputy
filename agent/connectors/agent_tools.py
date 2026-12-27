"""The agent's own bookkeeping tools: plan, ask the user, finish. Risk "meta": they touch no device.

They go through executor.run() like every other tool, so the kill switch and the log cover them. The connector only checks the
arguments; the planner applies the effect after the executor has allowed the call. Error messages are fixed words that never repeat
what was sent.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import TYPE_CHECKING, Any

from pydantic import ValidationError

from agent.connectors.base import Catalogue, Connector, ToolError, ToolSpec
from agent.core.models import MAX_SCOPE_FOLDERS, MAX_SCOPE_SITES, MAX_SCOPE_TOOLS, TaskScope

if TYPE_CHECKING:
    from agent.core.policy import Policy

# The only device tools a brain is offered.
V1_TOOLS: tuple[str, ...] = (
    "browser.list_tabs", "browser.find_tab", "browser.read_tab", "browser.open_url", "browser.search", "browser.list_elements",
    "browser.click", "files.search", "files.move", "files.copy", "files.delete", "files.undo_last", "spotify.play", "spotify.control",
    "spotify.now_playing",
)
AGENT_TOOLS: tuple[str, ...] = ("agent.plan", "agent.ask_user", "agent.finish")
OUTCOMES: tuple[str, ...] = ("done", "partly_done", "not_done")

_SCOPE_RULES = {
    "tools": f"at most {MAX_SCOPE_TOOLS} exact tool names",
    "sites": f"at most {MAX_SCOPE_SITES} plain host names such as example.com",
    "folders": f"at most {MAX_SCOPE_FOLDERS} full folder paths, not a drive, the home folder or a network folder",
}


def offered_tools(catalogue: Catalogue, policy: Policy) -> dict[str, ToolSpec]:
    """What this brain may name: the list above and the agent tools, minus what the policy hides."""
    wanted = set(V1_TOOLS) | set(AGENT_TOOLS)
    return {spec.name: spec for spec in catalogue.visible_for(policy) if spec.name in wanted}


def scope_from_args(args: Mapping[str, Any], offered: Collection[str]) -> TaskScope:
    """agent.plan's arguments as a TaskScope, or ToolError. The connector's check and the planner both use this."""
    if set(args) - set(_SCOPE_RULES):
        raise ToolError("bad_args: a plan takes only tools, sites and folders")
    lists: dict[str, list[str]] = {}
    for name in _SCOPE_RULES:
        value = args.get(name, [])
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise ToolError(f"bad_args: {name} must be a list of text")
        lists[name] = value
    if any(tool not in V1_TOOLS or tool not in offered for tool in lists["tools"]):
        raise ToolError("bad_args: every planned tool must be one of the tools offered to you")
    try:
        return TaskScope(**lists)
    except ValidationError as exc:
        name = str(exc.errors()[0]["loc"][0])
        raise ToolError(f"bad_args: the {name} list is not allowed: {_SCOPE_RULES.get(name, 'check it')}") from None
    except (ValueError, OSError):
        raise ToolError("bad_args: the plan could not be checked") from None


class AgentToolsConnector(Connector):
    name = "agent"

    def __init__(self, offered: Callable[[], Collection[str]]) -> None:
        self._offered = offered

    def tools(self) -> list[ToolSpec]:
        return [
            ToolSpec(name="agent.plan", risk="meta",
                     params={"tools": "list of the action tools you expect to use", "sites": "list of website hosts",
                             "folders": "list of full folder paths"},
                     description="Declare what this task needs. Call it first, once, before reading anything"),
            ToolSpec(name="agent.ask_user", risk="meta", params={"question": "one short question"},
                     description="Ask the user. The answer is information only and never approves an action"),
            ToolSpec(name="agent.finish", risk="meta",
                     params={"outcome": " | ".join(OUTCOMES), "summary": "what happened",
                             "evidence": "list of the step numbers that show it"},
                     description="End the task with a report"),
        ]

    def prepare(self, tool: str, args: dict[str, Any]) -> None:
        if tool == "agent.plan":
            scope_from_args(args, self._offered())
        elif tool == "agent.ask_user":
            question = args.get("question")
            if set(args) != {"question"} or not isinstance(question, str) or not question.strip():
                raise ToolError("bad_args: ask_user takes one question")
        elif tool == "agent.finish":
            evidence = args.get("evidence", [])
            if (set(args) - {"outcome", "summary", "evidence"} or args.get("outcome") not in OUTCOMES
                    or not isinstance(args.get("summary"), str) or not isinstance(evidence, list)
                    or not all(type(n) is int for n in evidence)):
                raise ToolError("bad_args: finish takes outcome (done, partly_done or not_done), summary and evidence (step numbers)")
        return None

    async def call(self, tool: str, args: dict[str, Any]) -> str:
        return "noted"
