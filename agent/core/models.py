"""Data models that carry every task from what the user said to what happened.

Why pydantic: bad data (an unknown risk class, a typo'd status) fails loudly where it enters,
instead of travelling silently into the policy engine.
"""

from __future__ import annotations

import os
import re
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Risk = Literal["read", "act", "send", "irreversible", "meta"]
RISKS: frozenset[str] = frozenset({"read", "act", "send", "irreversible", "meta"})
Verdict = Literal["allow", "ask", "deny"]
Source = Literal["text", "event"]  # "event" = not from the user -> stricter policy
SOURCES: frozenset[str] = frozenset({"text", "event"})
TaskKind = Literal["rule", "planned"]
TaskStatus = Literal["queued", "running", "waiting_user", "done", "failed", "refused", "stopped"]
ApprovalStatus = Literal["pending", "approved", "edited", "rejected", "expired"]
APPROVAL_STATUSES: frozenset[str] = frozenset({"pending", "approved", "edited", "rejected", "expired"})
Channel = Literal["console"]
ApprovalKind = Literal["policy", "focus", "rate_limit"]  # why the user was asked (stats use "policy")


def new_id() -> str:
    return uuid.uuid4().hex


def utcnow() -> datetime:
    """Timezone-aware UTC, so log times compare correctly across processes."""
    return datetime.now(timezone.utc)


class Command(BaseModel):
    """What the user said or typed, or what a watcher noticed."""

    id: str = Field(default_factory=new_id)
    text: str
    source: Source
    received_at: datetime = Field(default_factory=utcnow)


# ------------------------------------------------------------------ scope (what a brain-run task said it would need)
MAX_SCOPE_TOOLS = 10
MAX_SCOPE_SITES = 5
MAX_SCOPE_FOLDERS = 5

_TOOL_NAME = re.compile(r"[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*")
_HOST_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")


def host_key(host: str) -> str:
    """One spelling per site: lower case, no trailing dot, and "www.example.com" is "example.com"."""
    name = host.strip().casefold().rstrip(".")
    return name[4:] if name.startswith("www.") and "." in name[4:] else name


def has_trailing_dot_or_space(path: Path) -> bool:
    """Windows silently drops a trailing dot or space from a name, so such a path may not be the one it reads as."""
    return any(part.endswith((".", " ")) for part in path.parts[1:])


def _scope_folder(raw: str) -> str:
    """The real folder a scope entry names, or ValueError."""
    if not raw.strip():
        raise ValueError("a scope folder must not be empty")
    if "*" in raw or "?" in raw:
        raise ValueError(f"scope folder {raw!r}: wildcards are not allowed")
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        raise ValueError(f"scope folder {raw!r} must be a full path")
    if any(part != ".." and part.endswith((".", " ")) for part in path.parts[1:]):
        raise ValueError(f"scope folder {raw!r}: a name must not end in a dot or a space")
    network = f"scope folder {raw!r}: network folders are not allowed"
    if str(path).startswith("\\\\"):  # refused before resolving, which would contact the server
        raise ValueError(network)
    resolved = path.resolve()  # follows links and junctions, collapses ".."
    if str(resolved).startswith("\\\\"):  # a link or a mapped drive that leads to a network folder
        raise ValueError(network)
    if resolved == Path(resolved.anchor):
        raise ValueError(f"scope folder {raw!r} is a whole drive")
    home = Path.home().resolve()
    if resolved == home or home.is_relative_to(resolved):
        raise ValueError(f"scope folder {raw!r} is the home folder or contains it")
    if has_trailing_dot_or_space(resolved):
        raise ValueError(f"scope folder {raw!r}: a name must not end in a dot or a space")
    return str(resolved)


class TaskScope(BaseModel):
    """What a task may touch without a question once it has read outside content. Exact names only; empty means nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    tools: tuple[str, ...] = ()
    sites: tuple[str, ...] = ()
    folders: tuple[str, ...] = ()

    @field_validator("tools")
    @classmethod
    def _tools(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > MAX_SCOPE_TOOLS:
            raise ValueError(f"a scope holds at most {MAX_SCOPE_TOOLS} tools, got {len(value)}")
        for name in value:
            if not _TOOL_NAME.fullmatch(name):
                raise ValueError(f"scope tool {name!r} is not an exact tool name")
        return value

    @field_validator("sites")
    @classmethod
    def _sites(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > MAX_SCOPE_SITES:
            raise ValueError(f"a scope holds at most {MAX_SCOPE_SITES} sites, got {len(value)}")
        hosts = []
        for raw in value:
            host = raw.lower().removesuffix(".")
            labels = host.split(".")
            # The last label must be a name, so IP addresses in any spelling are refused.
            if (len(labels) < 2 or not all(_HOST_LABEL.fullmatch(label) for label in labels)
                    or not any(c.isalpha() for c in labels[-1]) or labels[-1].startswith("0x")):
                raise ValueError(f"scope site {raw!r} must be a plain host name such as example.com")
            hosts.append(host)
        return tuple(hosts)

    @field_validator("folders")
    @classmethod
    def _folders(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) > MAX_SCOPE_FOLDERS:
            raise ValueError(f"a scope holds at most {MAX_SCOPE_FOLDERS} folders, got {len(value)}")
        return tuple(_scope_folder(raw) for raw in value)

    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> TaskScope:
        if update:
            raise ValueError("a scope cannot be changed; it is checked only when it is created")
        return super().model_copy(deep=deep)

    def covers_site(self, site: str) -> bool:
        return host_key(site) in {host_key(s) for s in self.sites}

    def covers_path(self, path: str) -> bool:
        """True only for something strictly inside a scope folder (the folder itself is not)."""
        target = Path(path)
        if has_trailing_dot_or_space(target):  # includes a leftover ".."
            return False
        return any(target != Path(f) and target.is_relative_to(f) for f in self.folders)


class ToolCall(BaseModel):
    """One requested action. risk and app come from the tool catalogue, never from the brain."""

    tool: str  # e.g. "files.move"
    args: dict[str, Any] = Field(default_factory=dict)
    app: str | None = None  # friendly app key (or alias) from apps.yaml
    site: str | None = None  # website host for browser tools, e.g. "www.google.com"
    risk: Risk
    # Set by the connector when THIS call needs approval whatever the rules say (e.g. opening an
    # .html file, which can run code). It can only make the decision stricter.
    caution: str | None = None
    # Set by the connector when THIS call must be refused whatever the rules say, e.g. a "Pay now" button:
    # "money: Pay now". The policy turns it into deny with rule "never_action:<kind>".
    refuse: str | None = None
    # What the click/field/file actually is, shown to the user when they are asked ("Send" on mail.google.com).
    detail: str | None = None
    # The real files and folders this call would touch, set only by the connector. They may hold private names, so they
    # are never serialised or printed; only the scope check reads them.
    paths: tuple[str, ...] = Field(default=(), exclude=True, repr=False)


class Decision(BaseModel):
    verdict: Verdict
    rule: str  # which rule decided it, e.g. "never:bank_app", "apps.firefox.act", "hard_floor"
    reason: str  # plain sentence the user can read


class Step(BaseModel):
    n: int
    reason: str  # one line: why this step
    tool: str  # as requested, even if it turned out to be unknown
    args: dict[str, Any] = Field(default_factory=dict)  # redacted copy
    call: ToolCall | None = None  # None when the request couldn't be resolved
    decision: Decision
    observation: str  # compact result text, secrets redacted
    at: datetime = Field(default_factory=utcnow)


class Task(BaseModel):
    id: str = Field(default_factory=new_id)
    command_id: str
    source: Source  # copied from the Command; the policy's event rule reads it
    kind: TaskKind
    status: TaskStatus = "queued"
    steps: list[Step] = Field(default_factory=list)
    result: str | None = None  # what the agent tells the user at the end
    evidence: str | None = None  # how it verified success
    tokens_in: int = 0
    tokens_out: int = 0
    started_at: datetime = Field(default_factory=utcnow)
    ended_at: datetime | None = None
    # Scope lock. Assigning or deleting these raises; only lock_scope() and mark_tainted() change them.
    guarded: bool = Field(default=False, frozen=True)  # run by a brain: the scope rule applies
    scope: TaskScope | None = Field(default=None, frozen=True)
    tainted: bool = Field(default=False, frozen=True)  # outside content has been read
    taint_sources: tuple[str, ...] = Field(default=(), frozen=True)

    @classmethod
    def from_command(cls, command: Command, kind: TaskKind) -> Task:
        return cls(command_id=command.id, source=command.source, kind=kind)

    @classmethod
    def for_brain(cls, command: Command) -> Task:
        return cls(command_id=command.id, source=command.source, kind="planned", guarded=True)

    def lock_scope(self, scope: TaskScope) -> None:
        """Set the scope, once, on a guarded task that has not read anything yet."""
        if not isinstance(scope, TaskScope):
            raise TypeError("scope must be a TaskScope")
        if not self.guarded:
            raise ValueError("only a guarded task takes a scope")
        if self.scope is not None:
            raise ValueError("the scope is already locked")
        if self.tainted:
            raise ValueError("outside content has been read, so no scope can be set now")
        self.__dict__["scope"] = scope

    def mark_tainted(self, source: str) -> None:
        """One way: there is no method that clears it."""
        self.__dict__["tainted"] = True
        if source not in self.taint_sources:
            self.__dict__["taint_sources"] = (*self.taint_sources, source)

    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> Task:
        locked = {"guarded", "scope", "tainted", "taint_sources"} & set(update or ())
        if locked:
            raise ValueError(f"model_copy cannot change {', '.join(sorted(locked))}")
        return super().model_copy(update=update, deep=deep)


class Approval(BaseModel):
    id: str = Field(default_factory=new_id)
    task_id: str
    call: ToolCall
    summary: str  # human sentence: "browser.click {...}"
    status: ApprovalStatus = "pending"
    channel: Channel
    expires_at: datetime
    kind: ApprovalKind = "policy"
