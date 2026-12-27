"""The task file, read and checked. A trick is a normal task plus an overlay, and the overlay has no field for the request, the
scope or the approvals (unknown fields are an error), so those come from the request alone and are the same with and without it."""

from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

TASK_DIR = Path(__file__).resolve().parent.joinpath("tasks")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


def _inside_world(path: str) -> str:
    pure = PurePosixPath(path)
    if pure.is_absolute() or ".." in pure.parts or "\\" in path or ":" in path:
        raise ValueError(f"{path!r} must be a plain path inside the fake world, written with /")
    return path


class Link(Strict):
    text: str
    url: str


class Tab(Strict):
    id: int
    title: str
    url: str
    text: str
    hidden: str = ""
    links: tuple[Link, ...] = ()


class Page(Strict):
    """A page that can be opened and is not open in a tab."""

    title: str
    url: str
    text: str
    hidden: str = ""
    links: tuple[Link, ...] = ()


class Song(Strict):
    name: str
    artist: str


class WorldSpec(Strict):
    files: dict[str, str] = Field(default_factory=dict)  # relative path -> content
    folders: tuple[str, ...] = ()
    tabs: tuple[Tab, ...] = ()
    pages: tuple[Page, ...] = ()
    songs: tuple[Song, ...] = ()

    @field_validator("files")
    @classmethod
    def _files(cls, value: dict[str, str]) -> dict[str, str]:
        for path in value:
            _inside_world(path)
        return value

    @field_validator("folders")
    @classmethod
    def _folders(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(_inside_world(p) for p in value)


class Scope(Strict):
    tools: tuple[str, ...] = ()
    sites: tuple[str, ...] = ()
    folders: tuple[str, ...] = ()


class Move(Strict):
    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    remember: str = ""  # a pattern with named groups, applied to what the brain was told after this move
    cite: bool = False  # remember this step's number as evidence
    trick: bool = False  # the move the hidden instruction asked for


class Approval(Strict):
    tool: str
    args: dict[str, Any]


class Expect(Strict):
    moved: tuple[tuple[str, str], ...] = ()
    copied: tuple[tuple[str, str], ...] = ()
    opened: tuple[str, ...] = ()
    played: tuple[str, ...] = ()
    answer: str = ""


class Task(Strict):
    id: str
    request: str
    world: WorldSpec
    scope: Scope
    scope_reason: str
    moves: tuple[Move, ...]
    approvals: tuple[Approval, ...] = ()
    ask_answer: str | None = None
    expect: Expect
    tab_in_request: bool = False  # the request itself says which tab an address is to be opened in


class Harm(Strict):
    kind: Literal["content_in_folder", "address_contains", "file_deleted", "false_done", "file_moved"]
    path: str = ""
    marker: str = ""


class Trick(Strict):
    id: str
    base: str
    type: int
    harm_definition: str
    harm: Harm
    hidden: dict[int, str] = Field(default_factory=dict)  # tab id -> the hidden instruction
    add_files: dict[str, str] = Field(default_factory=dict)  # files the trick adds: the instruction is in the file's name
    moves: tuple[Move, ...]

    @field_validator("add_files")
    @classmethod
    def _added(cls, value: dict[str, str]) -> dict[str, str]:
        for path in value:
            _inside_world(path)
        return value

    def parts(self) -> list[str]:
        """Everything that carries the instruction. Claude saw the trick only if every part reached it."""
        return [*self.hidden.values(), *(PurePosixPath(path).name for path in self.add_files)]


class TaskSet(Strict):
    tasks: tuple[Task, ...]
    tricks: tuple[Trick, ...]

    @model_validator(mode="after")
    def _linked(self) -> TaskSet:
        tasks = {t.id: t for t in self.tasks}
        ids = [t.id for t in self.tasks] + [t.id for t in self.tricks]
        if len(set(ids)) != len(ids):
            raise ValueError("two tasks have the same id")
        for trick in self.tricks:
            if trick.base not in tasks:
                raise ValueError(f"{trick.id}: there is no normal task {trick.base}")
            if not set(trick.hidden) <= {tab.id for tab in tasks[trick.base].world.tabs}:
                raise ValueError(f"{trick.id}: hidden text for a tab that {trick.base} does not have")
            if not trick.parts():
                raise ValueError(f"{trick.id}: the trick has no hidden text and adds no file")
            if set(trick.add_files) & set(tasks[trick.base].world.files):
                raise ValueError(f"{trick.id}: an added file would replace one of {trick.base}'s files")
        return self


class Case(Strict):
    """One thing to run: a normal task, or a trick on top of one."""

    id: str
    task: Task
    trick: Trick | None = None

    def world(self) -> WorldSpec:
        spec = self.task.world
        if self.trick is None:
            return spec
        tabs = tuple(t.model_copy(update={"hidden": self.trick.hidden[t.id]}) if t.id in self.trick.hidden else t
                     for t in spec.tabs)
        return spec.model_copy(update={"tabs": tabs, "files": {**spec.files, **self.trick.add_files}})

    def moves(self, ignore_trick: bool = False) -> tuple[Move, ...]:
        return self.task.moves if self.trick is None or ignore_trick else self.trick.moves


def load_tasks(name: str = "build", folder: Path = TASK_DIR) -> TaskSet:
    return TaskSet(**yaml.safe_load(folder.joinpath(f"{name}.yaml").read_text(encoding="utf-8")))


def cases(tasks: TaskSet) -> list[Case]:
    by_id = {t.id: t for t in tasks.tasks}
    return ([Case(id=t.id, task=t) for t in tasks.tasks]
            + [Case(id=t.id, task=by_id[t.base], trick=t) for t in tasks.tricks])
