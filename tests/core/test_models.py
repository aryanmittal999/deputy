"""Data models reject bad values where they enter the system."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from agent.core.models import Command, Task, ToolCall


def test_task_copies_source_from_command() -> None:
    cmd = Command(text="check the invite", source="event")
    task = Task.from_command(cmd, kind="planned")
    assert task.source == "event"
    assert task.command_id == cmd.id
    assert task.status == "queued"
    assert task.steps == []


def test_unknown_risk_class_is_rejected() -> None:
    with pytest.raises(ValidationError):
        ToolCall(tool="desk.tap", args={}, risk="dangerous")


def test_unknown_source_is_rejected() -> None:
    with pytest.raises(ValidationError):
        Command(text="hi", source="email")


def test_meta_is_a_valid_risk_class() -> None:
    assert ToolCall(tool="agent.finish", risk="meta").risk == "meta"
