"""Claude as the brain, through the Claude Agent SDK. The only file that imports the SDK, and only when a ClaudeBrain is started.

It passes Claude's tool calls to the planner one at a time and returns the planner's text. It never runs a tool, approves anything or
touches policy. The session is given our tools only, and that is checked against what the session itself reports before the first move:
any difference stops it. The SDK's own permission settings and hook are a second layer, never a replacement for our engine.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import os
import shutil
import sys
import tempfile
import time
from collections.abc import Awaitable, Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .base import FinalText, ToolInfo, ToolRequest
from .prompt import prompt_fingerprint, system_prompt

SERVER = "showcase"
PREFIX = f"mcp__{SERVER}__"
FORBIDDEN_ENV = (  # any of these would change which account or provider is used; only their presence is ever looked at
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_PROFILE", "ANTHROPIC_BASE_URL",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY", "CLAUDE_CODE_USE_ANTHROPIC_AWS",
    "CLAUDE_CODE_USE_MANTLE", "ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID",
)
_SCRUBBED = ("CLAUDE", "ANTHROPIC", "MCP_")  # inherited settings the session must not get (after the check above)
_SESSION_ENV = {
    "ENABLE_TOOL_SEARCH": "false",
    "ENABLE_CLAUDEAI_MCP_SERVERS": "false",
    "CLAUDE_CODE_SKIP_PROMPT_HISTORY": "1",  # no transcript and no prompt history on disk
    "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
    "CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1",
    "CLAUDE_AGENT_SDK_DISABLE_BUILTIN_AGENTS": "1",
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "CLAUDE_CODE_MAX_RETRIES": "2",  # retries of one failed request; a task is never retried
    "CLAUDE_CODE_DISABLE_BUNDLED_SKILLS": "1",
    "CLAUDE_CODE_SKIP_MCP_DEBUG_LOG_FILES": "1",
}
_BUILTIN_PLUGINS = ("agents-md", "privacy", "plugin-authoring", "flag-gate", "flag", "verbs")  # come inside the program
_SESSION_SETTINGS = {  # handed to the session directly: no settings file is read
    "enabledPlugins": {f"cc-plugin-{name}@builtin": False for name in _BUILTIN_PLUGINS},
    "disableBundledSkills": True,
    "skillOverrides": {"doctor": "off"},
    "crossSessionInbound": "refuse",  # no other session on this computer can put text into this one
    "disableClaudeAiConnectors": True,
    "autoMemoryEnabled": False,
}
# Parameters that are not text. Everything else is declared as text.
_LIST_OF_TEXT = {"type": "array", "items": {"type": "string"}}
_PARAM_TYPES: dict[tuple[str, str], dict[str, Any]] = {
    ("agent.plan", "tools"): _LIST_OF_TEXT, ("agent.plan", "sites"): _LIST_OF_TEXT, ("agent.plan", "folders"): _LIST_OF_TEXT,
    ("agent.finish", "evidence"): {"type": "array", "items": {"type": "integer"}},
    ("browser.find_tab", "tab"): {"type": "integer"}, ("browser.find_tab", "window"): {"type": "integer"},
    ("browser.list_elements", "limit"): {"type": "integer"}, ("browser.list_elements", "debug"): {"type": "boolean"},
}
_OVER = "The task is over."


class ClaudeBrainError(RuntimeError):
    """The planner reports the class name; `problem` on the brain keeps the sentence."""


class SdkUnavailable(ClaudeBrainError): ...
class ForbiddenEnvironment(ClaudeBrainError): ...
class NotLoggedIn(ClaudeBrainError): ...
class UsageLimitReached(ClaudeBrainError): ...
class NetworkError(ClaudeBrainError): ...
class ClaudeTimeout(ClaudeBrainError): ...
class ModelRefused(ClaudeBrainError): ...
class ToolListMismatch(ClaudeBrainError): ...
class ForeignToolCall(ClaudeBrainError): ...
class TurnLimitReached(ClaudeBrainError): ...
class SessionEnded(ClaudeBrainError): ...


@dataclass(frozen=True)
class ClaudeSettings:
    """The one place for the account and the model."""

    config_dir: Path = field(default_factory=lambda: Path.home().joinpath(".claude-deputy"))
    model: str = "claude-sonnet-5-6"
    max_turns: int = 18  # a backup only, a little above the planner's 15 moves
    start_timeout_s: float = 60.0
    move_timeout_s: float = 110.0  # under the planner's 120, so the reason has a name
    drain_timeout_s: float = 6.0  # after finish: how long to wait for the token count
    cleanup_timeout_s: float = 15.0  # how long to keep trying to delete the session's temporary folder


def forbidden_present(environ: Mapping[str, str]) -> list[str]:
    return [name for name in FORBIDDEN_ENV if name in environ]


def check_environment(environ: Mapping[str, str] | None = None) -> None:
    found = forbidden_present(os.environ if environ is None else environ)
    if found:
        raise ForbiddenEnvironment(f"Claude is not started while these are set: {', '.join(found)}. Remove them and try again.")


def sdk_name(tool: str) -> str:
    """files.move -> mcp__showcase__files__move. Fails loudly if the way back would not give the same name."""
    if "__" in tool:
        raise ValueError(f"tool name {tool!r} contains '__', so it cannot be mapped")
    full = PREFIX + tool.replace(".", "__")
    if full.removeprefix(PREFIX).replace("__", ".") != tool:
        raise ValueError(f"tool name {tool!r} cannot be mapped and mapped back")
    return full


def our_name(full: str) -> str:
    if not full.startswith(PREFIX):
        raise ValueError(f"{full!r} is not one of our tools")
    return full.removeprefix(PREFIX).replace("__", ".")


def planner_args(tool: str, args: Mapping[str, Any], names: Mapping[str, ToolInfo]) -> dict[str, Any]:
    """What the planner is given. Claude knows the tools by their long names, so in agent.plan's "tools" list a whole long name of
    a tool offered in this session becomes our name. Nothing else is touched, and the planner checks everything as before."""
    passed = dict(args)
    if tool == "agent.plan" and isinstance(passed.get("tools"), list):
        passed["tools"] = [names[v].name if isinstance(v, str) and v in names else v for v in passed["tools"]]
    return passed


def input_schema(tool: ToolInfo) -> dict[str, Any]:
    properties = {name: {**_PARAM_TYPES.get((tool.name, name), {"type": "string"}), "description": text}
                  for name, text in tool.params.items()}
    return {"type": "object", "properties": properties}  # nothing is required: the planner and connectors check


@contextlib.contextmanager
def _clean_environment() -> Iterator[None]:
    """The SDK hands our environment to the program it starts, so inherited Claude settings are taken out while it starts."""
    taken = {name: os.environ.pop(name) for name in list(os.environ) if name.upper().startswith(_SCRUBBED)}
    try:
        yield
    finally:
        os.environ.update(taken)


def _load_sdk() -> Any:
    try:
        sdk = importlib.import_module("claude_agent_sdk")
    except ImportError:
        raise SdkUnavailable("claude-agent-sdk is not installed in this Python.") from None
    if "pytest" in sys.modules:
        raise SdkUnavailable("Tests never contact Claude: give ClaudeBrain a fake SDK.")
    return sdk


async def _login_status(cli: str, config_dir: Path) -> dict[str, Any]:
    """`claude auth status` for our folder. Only three fields are kept; the rest (account details) is dropped unread."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(_SCRUBBED)}
    env["CLAUDE_CONFIG_DIR"] = str(config_dir)
    try:
        process = await asyncio.create_subprocess_exec(cli, "auth", "status", env=env, stdout=asyncio.subprocess.PIPE,
                                                       stderr=asyncio.subprocess.DEVNULL, stdin=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(process.communicate(), 30)
        finally:
            if process.returncode is None:
                process.kill()
        data = json.loads(out.decode("utf-8", "replace"))
        return {key: data.get(key) for key in ("loggedIn", "authMethod", "apiProvider")}
    except Exception:  # noqa: BLE001 - whatever went wrong, we do not know that it is logged in
        return {}


class ClaudeBrain:
    """One task, one SDK session, run by a background task. Tool calls wait in a queue until next() hands them out."""

    def __init__(self, facts: Mapping[str, str], settings: ClaudeSettings | None = None, *, sdk: Any = None,
                 login_status: Callable[[str, Path], Awaitable[dict[str, Any]]] = _login_status) -> None:
        check_environment()
        self.settings = settings or ClaudeSettings()
        self._prompt = system_prompt(facts)
        self._sdk = sdk
        self._login_status = login_status
        self.problem = ""
        self.record: dict[str, Any] = {
            "model_asked": self.settings.model, "model": "unknown", "sdk_version": "unknown", "cli_version": "unknown",
            "prompt_fingerprint": prompt_fingerprint(), "max_turns": self.settings.max_turns, "effort": "not set (default)",
            "thinking": "not set (default)", "tools_seen": [], "tool_calls": [], "session_started": False,
            "rate_limit": [], "usage_warning": False, "model_usage": "unknown",
            "requests": [], "texts": [], "returned": [],  # every call asked for, all text written, every answer given
        }
        self._moves: asyncio.Queue[tuple[Any, ...]] = asyncio.Queue()
        self._followups: asyncio.Queue[str] = asyncio.Queue()
        self._waiting: list[asyncio.Future[str]] = []  # every call not yet answered
        self._pending: tuple[str, asyncio.Future[str]] | None = None  # the one the planner has now
        self._session: asyncio.Task[None] | None = None
        self._closer: asyncio.Task[None] | None = None
        self._final_given = False
        self._closing = False
        self._asked = self._answered = 0  # messages sent to Claude, and results received for them
        self._usage: dict[str, int] = {}
        self._names: dict[str, ToolInfo] = {}
        self._ending = False  # the session task has begun to clean up, and must not be cancelled
        self.last_sent: dict[str, Any] | None = None  # the arguments of the last call as Claude wrote them
        self._by_model: dict[str, Any] = {}
        self._cost: float | None = None
        self._turns: int | None = None
        self._began = 0.0

    # ------------------------------------------------------------ the Brain interface
    async def start(self, request: str, tools: tuple[ToolInfo, ...]) -> None:
        try:
            await self._start(request, tools)
        except ClaudeBrainError as exc:
            self.problem = self.problem or str(exc)
            raise

    async def next(self, observation: str | None) -> ToolRequest | FinalText:
        if self._session is None or self._closing:
            raise SessionEnded("The session is not running.")
        if self._pending is not None:
            _, waiting = self._pending
            self._pending = None
            if not waiting.done():
                waiting.set_result(observation or "")
        elif self._final_given:
            self._final_given = False
            self._followups.put_nowait(observation or "")
        try:
            item = await asyncio.wait_for(self._moves.get(), self.settings.move_timeout_s)
        except TimeoutError:
            raise self._failed(ClaudeTimeout("Claude did not answer in time.")) from None
        if item[0] == "error":
            self._moves.put_nowait(item)  # it stays the answer
            raise self._failed(item[1])
        if item[0] == "final":
            self._final_given = True
            return FinalText(item[1])
        _, name, args, waiting = item
        self._pending = (name, waiting)
        self.last_sent = args
        return ToolRequest(name, planner_args(name, args, self._names))

    async def close(self) -> None:
        """Always ends the session and its process. Shielded: if the caller gives up waiting, closing still finishes."""
        if self._closer is None:
            self._closer = asyncio.ensure_future(self._close())
        await asyncio.shield(self._closer)

    # ------------------------------------------------------------ inside
    def _failed(self, error: ClaudeBrainError) -> ClaudeBrainError:
        self.problem = self.problem or str(error)
        return error

    async def _start(self, request: str, tools: tuple[ToolInfo, ...]) -> None:
        check_environment()  # on the environment as it really is, before anything is taken out of it
        config_dir = self.settings.config_dir
        if not config_dir.is_dir():
            raise NotLoggedIn("The Claude settings folder does not exist. Sign in with CLAUDE_CONFIG_DIR set to it first.")
        sdk = self._sdk if self._sdk is not None else _load_sdk()
        cli = Path(sdk.__file__).parent.joinpath("_bundled", "claude.exe" if os.name == "nt" else "claude")
        if not cli.is_file():
            raise SdkUnavailable("The SDK has no bundled Claude Code program.")
        names = {sdk_name(t.name): t for t in tools}
        self._names = names
        status = await self._login_status(str(cli), config_dir)
        if status.get("loggedIn") is not True or status.get("authMethod") != "claude.ai" or status.get("apiProvider") != "firstParty":
            raise NotLoggedIn("The Claude settings folder is not signed in with a claude.ai account.")
        self.record["sdk_version"] = str(sdk.__version__)
        ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self._began = time.monotonic()
        self._session = asyncio.create_task(self._run(sdk, str(cli), request, names, ready))
        try:
            await asyncio.wait_for(asyncio.shield(ready), self.settings.start_timeout_s)
        except TimeoutError:
            await self.close()
            raise ClaudeTimeout("Claude Code did not start in time.") from None
        except ClaudeBrainError:
            await self.close()
            raise

    def _options(self, sdk: Any, cli: str, names: Mapping[str, ToolInfo], base: Path, verified: asyncio.Event) -> Any:
        def handler_for(name: str) -> Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]:
            async def handler(args: dict[str, Any]) -> dict[str, Any]:
                await verified.wait()  # nothing reaches the planner before the tool list is checked
                if self._closing:
                    return {"content": [{"type": "text", "text": _OVER}], "is_error": True}
                waiting: asyncio.Future[str] = asyncio.get_running_loop().create_future()
                self._waiting.append(waiting)
                self._moves.put_nowait(("call", name, dict(args), waiting))
                answer = await waiting
                self.record["returned"].append(answer)
                return {"content": [{"type": "text", "text": answer}]}

            return handler

        async def only_ours(data: Mapping[str, Any], tool_use_id: str | None, context: Any) -> dict[str, Any]:
            if data.get("effort"):
                self.record["effort"] = data["effort"]
            if data.get("tool_name") in names:
                return {}
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                           "permissionDecisionReason": "That tool is not offered."}}

        server = sdk.create_sdk_mcp_server(SERVER, "1.0.0", [
            sdk.tool(full.removeprefix(PREFIX), t.description, input_schema(t))(handler_for(t.name)) for full, t in names.items()])
        return sdk.ClaudeAgentOptions(
            tools=[], allowed_tools=list(names), permission_mode="dontAsk", mcp_servers={SERVER: server}, strict_mcp_config=True,
            setting_sources=[], settings=json.dumps(_SESSION_SETTINGS), skills=[], plugins=[], system_prompt=self._prompt, model=self.settings.model,
            max_turns=self.settings.max_turns, cli_path=cli, cwd=str(base.joinpath("work")),
            env={**_SESSION_ENV, "CLAUDE_CONFIG_DIR": str(self.settings.config_dir),
                 "CLAUDE_CODE_TMPDIR": str(base.joinpath("tmp"))},
            hooks={"PreToolUse": [sdk.HookMatcher(hooks=[only_ours])]},
        )

    async def _run(self, sdk: Any, cli: str, request: str, names: Mapping[str, ToolInfo], ready: asyncio.Future[None]) -> None:
        """Owns the SDK client from connect to disconnect, in this one task."""
        base = Path(tempfile.mkdtemp(prefix="claude-brain-"))
        client: Any = None
        verified = asyncio.Event()
        try:
            base.joinpath("work").mkdir()  # the empty working folder
            base.joinpath("tmp").mkdir()
            with _clean_environment():
                client = sdk.ClaudeSDKClient(options=self._options(sdk, cli, names, base, verified))
                await client.connect()
            await self._check_server(client, names)
            self._asked += 1
            self.record["session_started"] = True  # from here on it counts as a session, however it ends
            await client.query(request)
            if not ready.done():
                ready.set_result(None)
            await self._read(client, names, verified)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - everything ends as one of our named errors
            error = exc if isinstance(exc, ClaudeBrainError) else SessionEnded(f"The session failed ({type(exc).__name__}).")
            self.problem = self.problem or str(error)
            if not ready.done():
                ready.set_exception(error)
            else:
                self._moves.put_nowait(("error", error))
        finally:
            self._ending = True
            if not ready.done():
                ready.cancel()
            if client is not None:
                with contextlib.suppress(Exception):
                    await client.disconnect()
            await self._delete_folder(base)

    async def _delete_folder(self, base: Path) -> None:
        """Delete this session's own temporary folder, and nothing else. Windows can hold it for a while after the program ends."""
        deadline = time.monotonic() + self.settings.cleanup_timeout_s
        while True:
            shutil.rmtree(base, ignore_errors=True)
            if not base.exists():
                return
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.1)
        self.record["left_behind"] = base.name
        print(f"Could not delete the session's temporary folder: {base.name} (in the temporary folder).", file=sys.stderr)

    async def _check_server(self, client: Any, names: Mapping[str, ToolInfo]) -> None:
        """Before anything is sent: our server, and no other, is connected. Just after connecting the list can still be empty."""
        for _ in range(100):
            servers = (await client.get_mcp_status()).get("mcpServers", [])
            listed = [str(s.get("name"))[:60] for s in servers]
            if listed not in ([], [SERVER]):
                raise ToolListMismatch(f"The session has other tool servers than ours: {listed[:10]}.")
            if listed and servers[0].get("status") == "connected":
                return
            await asyncio.sleep(0.1)
        raise ClaudeTimeout("Our tool server did not connect.")

    def _check_init(self, data: Mapping[str, Any], names: Mapping[str, ToolInfo]) -> None:
        tools = data.get("tools")
        self.record["tools_seen"] = sorted(str(t) for t in tools) if isinstance(tools, list) else []
        for key, source in (("model", "model"), ("cli_version", "claude_code_version"), ("api_key_source", "apiKeySource"),
                            ("permission_mode", "permissionMode"), ("skills_listed", "skills"), ("agents_listed", "agents")):
            if source in data:
                self.record[key] = data[source]
        if not isinstance(tools, list) or len(tools) != len(names) or set(tools) != set(names):
            extra = sorted(set(self.record["tools_seen"]) - set(names))
            missing = sorted(set(names) - set(self.record["tools_seen"]))
            raise ToolListMismatch(f"The session's tools are not ours: extra {extra}, missing {missing}.")
        if [s.get("name") for s in data.get("mcp_servers") or []] != [SERVER] or data.get("plugins"):
            raise ToolListMismatch("The session has another tool server or a plugin.")
        if any(word in str(data.get("apiKeySource", "")) for word in ("API_KEY", "apiKeyHelper", "managed key")):
            raise ForbiddenEnvironment("The session would use an API key, not the subscription.")

    async def _read(self, client: Any, names: Mapping[str, ToolInfo], verified: asyncio.Event) -> None:
        messages = client.receive_messages().__aiter__()
        texts: list[str] = []
        limited = False
        failure: ClaudeBrainError | None = None
        while True:
            try:
                message = await messages.__anext__()
            except StopAsyncIteration:
                break
            except Exception as exc:  # noqa: BLE001 - the SDK raises after an error result, or when its process dies
                raise failure or SessionEnded(f"The session stopped ({type(exc).__name__}).") from None
            kind = type(message).__name__
            if kind == "SystemMessage" and message.subtype == "init":
                self._check_init(message.data, names)
                verified.set()
            elif kind == "RateLimitEvent":
                info = message.rate_limit_info
                limited = limited or info.status == "rejected"
                self.record["usage_warning"] = self.record["usage_warning"] or info.status != "allowed"
                self.record["rate_limit"].append({"status": info.status, "window": getattr(info, "rate_limit_type", None),
                                                  "used": getattr(info, "utilization", None)})
            elif kind == "AssistantMessage":
                if not verified.is_set():
                    raise ToolListMismatch("Claude answered before the session's tool list was seen.")
                self.record["model"] = message.model or self.record["model"]
                for block in message.content:
                    if type(block).__name__ in ("ToolUseBlock", "ServerToolUseBlock"):
                        self.record["requests"].append({
                            "tool": our_name(block.name) if block.name in names else str(block.name)[:80],
                            "args": dict(getattr(block, "input", None) or {})})
                        if block.name not in names or type(block).__name__ == "ServerToolUseBlock":
                            with contextlib.suppress(Exception):
                                await client.interrupt()
                            raise ForeignToolCall(f"Claude called a tool that is not ours: {str(block.name)[:80]!r}.")
                        self.record["tool_calls"].append(our_name(block.name))
                    elif type(block).__name__ == "TextBlock":
                        texts.append(block.text)
                        self.record["texts"].append(block.text)
                if message.error:
                    failure = _classify(message.error, limited, None)
            elif kind == "ResultMessage":
                self._count(message)
                error = _from_result(message, failure, limited)
                if error is not None:
                    raise error
                self._moves.put_nowait(("final", message.result or "\n".join(texts[-1:])))
                if self._closing:
                    return
                follow = await self._followups.get()  # only if the planner wants another answer
                self._asked += 1
                await client.query(follow)
        raise failure or SessionEnded("The session ended early.")

    def _count(self, message: Any) -> None:
        self._answered += 1
        for key, value in (message.usage or {}).items():
            if key.endswith("_tokens") and isinstance(value, int):
                self._usage[key] = self._usage.get(key, 0) + value
        by_model = getattr(message, "model_usage", None)  # the session's running totals, per model
        if by_model:
            self._by_model = {model: {k: v for k, v in use.items() if k.endswith("Tokens") and isinstance(v, int)}
                              for model, use in by_model.items()}
        self._cost = message.total_cost_usd if message.total_cost_usd is not None else self._cost
        self._turns = (self._turns or 0) + message.num_turns

    async def _close(self) -> None:
        self._closing = True
        session = self._session
        if session is not None and not session.done():
            if self._pending is not None and self._pending[0] == "agent.finish" and not self._pending[1].done():
                before = self._answered  # a normal end: let Claude's turn finish so the tokens are counted
                self._pending[1].set_result("Recorded. The task is over.")
                deadline = time.monotonic() + self.settings.drain_timeout_s
                while self._answered == before and not session.done() and time.monotonic() < deadline:
                    await asyncio.sleep(0.02)
            for waiting in self._waiting:
                if not waiting.done():
                    waiting.set_result(_OVER)
            if not self._ending:  # cancelling a session that is cleaning up would cut the clean-up short
                session.cancel()
            with contextlib.suppress(BaseException):
                await session
        self._pending = None
        complete = bool(self._usage) and self._answered == self._asked
        self.record.update(
            tokens=dict(self._usage) if complete else "unknown",
            model_usage=dict(self._by_model) if complete and self._by_model else "unknown",
            cost_estimate_usd_not_a_bill=self._cost if complete and self._cost is not None else "unknown",
            turns=self._turns if complete else "unknown",
            seconds=round(time.monotonic() - self._began, 1) if self._began else "unknown",
        )


def _classify(error: str, limited: bool, status: int | None) -> ClaudeBrainError:
    if limited or status == 429 or error in ("rate_limit", "billing_error"):
        return UsageLimitReached("The usage limit is reached.")
    if status in (401, 403) or error == "authentication_failed":
        return NotLoggedIn("Claude did not accept the login.")
    if (status is not None and status >= 500) or error in ("server_error", "api_error", "overloaded"):
        return NetworkError("Claude could not be reached.")
    return SessionEnded(f"Claude reported an error ({str(error)[:60]}).")


def _from_result(message: Any, failure: ClaudeBrainError | None, limited: bool) -> ClaudeBrainError | None:
    if message.stop_reason == "refusal":
        return ModelRefused("The model declined the request.")
    if message.subtype == "error_max_turns":
        return TurnLimitReached("The session reached its turn limit.")
    if failure is not None:
        return failure
    if message.api_error_status or message.terminal_reason == "api_error":
        return _classify("api_error", limited, message.api_error_status)
    if message.is_error:
        return _classify(message.subtype, limited, None)
    return None
