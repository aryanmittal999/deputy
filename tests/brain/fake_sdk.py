"""A stand-in for claude_agent_sdk that contacts nothing. A test writes a `script`: an async function that plays Claude."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from agent.brain import claude


def message(kind: str, **fields: Any) -> Any:
    """An object whose class has the SDK's name for it, which is all the adapter looks at."""
    return type(kind, (), {})() if not fields else type(kind, (), dict(fields))()


def result(**over: Any) -> Any:
    fields = {"subtype": "success", "is_error": False, "stop_reason": "end_turn", "result": "done", "num_turns": 1,
              "total_cost_usd": 0.01, "usage": {"input_tokens": 10, "output_tokens": 5}, "api_error_status": None,
              "terminal_reason": "completed"}
    return message("ResultMessage", **{**fields, **over})


class Session:
    def __init__(self, client: FakeClient) -> None:
        self.client = client
        self.options = client.options
        self.told: list[str] = []

    async def send(self, item: Any) -> None:
        await self.client.out.put(item)

    async def init(self, **over: Any) -> None:
        names = list(self.options.allowed_tools)
        data = {"tools": names, "mcp_servers": [{"name": claude.SERVER, "status": "connected"}], "plugins": [],
                "model": "claude-sonnet-5-6", "claude_code_version": "9.9.9", "apiKeySource": "none",
                "permissionMode": "dontAsk"}
        await self.send(message("SystemMessage", subtype="init", data={**data, **over}))

    async def said(self, *blocks: Any, error: str | None = None) -> None:
        await self.send(message("AssistantMessage", content=list(blocks), model="claude-sonnet-5-6", error=error))

    def block(self, tool: str, full: str | None = None, kind: str = "ToolUseBlock") -> Any:
        return message(kind, name=full or claude.sdk_name(tool), input={})

    def run_handler(self, tool: str, args: dict[str, Any]) -> asyncio.Task[Any]:
        handler = self.options.mcp_servers[claude.SERVER][claude.sdk_name(tool).removeprefix(claude.PREFIX)]
        task = asyncio.ensure_future(handler(args))
        self.client.handlers.append(task)
        return task

    async def use(self, tool: str, **args: Any) -> str:
        await self.said(self.block(tool))
        answer = await self.run_handler(tool, args)
        self.told.append(answer["content"][0]["text"])
        return self.told[-1]


class FakeClient:
    def __init__(self, sdk: FakeSdk, options: Any) -> None:
        self.sdk, self.options = sdk, options
        self.out: asyncio.Queue[Any] = asyncio.Queue()
        self.handlers: list[asyncio.Task[Any]] = []
        self.queries: list[str] = []
        self.disconnects = 0
        self.interrupts = 0
        self.tasks: list[Any] = []  # the asyncio task that connected, and that disconnected
        self.playing: asyncio.Task[Any] | None = None
        self.environment: dict[str, str] = {}
        self.folder: list[str] = []
        self.session = Session(self)

    async def connect(self) -> None:
        import os

        self.tasks.append(asyncio.current_task())
        self.environment = dict(os.environ)
        self.folder = [p.name for p in Path(self.options.cwd).iterdir()]
        if self.sdk.connect_error:
            raise self.sdk.connect_error

    async def get_mcp_status(self) -> dict[str, Any]:
        if self.sdk.empty_first:
            self.sdk.empty_first -= 1
            return {"mcpServers": []}
        return {"mcpServers": self.sdk.servers}

    async def query(self, text: str) -> None:
        self.queries.append(text)
        if self.playing is None:
            self.playing = asyncio.ensure_future(self._play())

    async def _play(self) -> None:
        try:
            await self.sdk.script(self.session)
        except Exception as exc:  # noqa: BLE001 - shown to the reader, as the SDK would
            await self.out.put(exc)
        await self.out.put(None)

    async def receive_messages(self) -> Any:
        while (item := await self.out.get()) is not None:
            if isinstance(item, Exception):
                raise item
            yield item

    async def interrupt(self) -> None:
        self.interrupts += 1

    async def disconnect(self) -> None:
        self.disconnects += 1
        self.tasks.append(asyncio.current_task())
        await asyncio.sleep(self.sdk.disconnect_delay)
        for task in (self.playing, *self.handlers):
            if task is not None and not task.done():
                task.cancel()


class FakeSdk:
    __version__ = "0.0.0-fake"

    def __init__(self, folder: Path, script: Any = None) -> None:
        bundled = folder.joinpath("_bundled")
        bundled.mkdir(parents=True, exist_ok=True)
        for name in ("claude.exe", "claude"):
            bundled.joinpath(name).write_bytes(b"")
        self.__file__ = str(folder.joinpath("__init__.py"))
        self.script = script
        self.clients: list[FakeClient] = []
        self.servers: list[dict[str, Any]] = [{"name": claude.SERVER, "status": "connected"}]
        self.empty_first = 0  # how many status answers come before any server is listed
        self.disconnect_delay = 0.0  # how long ending the program takes
        self.connect_error: Exception | None = None
        self.ClaudeAgentOptions = SimpleNamespace
        self.HookMatcher = SimpleNamespace

    def tool(self, name: str, description: str, schema: dict[str, Any]) -> Any:
        return lambda handler: (name, handler)

    def create_sdk_mcp_server(self, name: str, version: str, tools: list[Any]) -> dict[str, Any]:
        return dict(tools)

    def ClaudeSDKClient(self, options: Any) -> FakeClient:  # noqa: N802 - the SDK's name
        self.clients.append(FakeClient(self, options))
        return self.clients[-1]


async def logged_in(cli: str, config_dir: Path) -> dict[str, Any]:
    return {"loggedIn": True, "authMethod": "claude.ai", "apiProvider": "firstParty"}


def brain_with(tmp_path: Path, script: Any = None, login: Any = logged_in, **settings: Any) -> tuple[claude.ClaudeBrain, FakeSdk]:
    config_dir = tmp_path.joinpath("claude-config")
    config_dir.mkdir(exist_ok=True)
    sdk = FakeSdk(tmp_path.joinpath("sdk"), script)
    options = claude.ClaudeSettings(**{"config_dir": config_dir, "move_timeout_s": 5.0, "drain_timeout_s": 1.0, **settings})
    return claude.ClaudeBrain({"The user's folder": str(tmp_path)}, options, sdk=sdk, login_status=login), sdk
