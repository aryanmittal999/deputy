"""Shared fixtures. Imports are inside fixtures so each component's tests only need its own code."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest


@pytest.fixture(scope="session")
def config() -> Any:
    """The REAL config files, so a mistake in permissions.yaml fails a test, not a real task."""
    from agent.core.config import load_config

    return load_config()


@pytest.fixture
def task_factory() -> Callable[..., Any]:
    from agent.core.models import Command, Task

    def make(source: str = "text", text: str = "test command", kind: str = "planned") -> Task:
        return Task.from_command(Command(text=text, source=source), kind=kind)

    return make


@pytest.fixture
def kill_switch() -> Any:
    from agent.core.kill_switch import KillSwitch

    return KillSwitch()


@pytest.fixture
def policy(config: Any, kill_switch: Any) -> Any:
    from agent.core.policy import Policy

    return Policy(config.permissions, config.apps, kill_switch)


@pytest.fixture
def db() -> Iterator[Any]:
    from agent.records import Records

    records = Records()
    yield records
    records.close()


@pytest.fixture
def activity(db: Any, tmp_path: Any, config: Any) -> Iterator[Any]:
    from agent.core.activity import ActivityLog

    log = ActivityLog(db, tmp_path / "logs", config.permissions.redact)
    yield log
    log.close()


@pytest.fixture
def connector() -> Any:
    from tests.fakes import FakeConnector

    return FakeConnector()


@pytest.fixture
def catalogue(connector: Any) -> Any:
    from agent.connectors.base import Catalogue

    cat = Catalogue()
    cat.register(connector)
    return cat


@pytest.fixture
def make_executor(catalogue: Any, policy: Any, activity: Any, kill_switch: Any, config: Any) -> Callable[..., Any]:
    from agent.core.executor import Executor
    from tests.fakes import FakeApprover

    def make(approver: Any = None, timeout: float = 2.0) -> Executor:
        return Executor(catalogue=catalogue, policy=policy,
                        approver=approver if approver is not None else FakeApprover("rejected"),
                        activity=activity, kill_switch=kill_switch, redact_kinds=config.permissions.redact,
                        approval_timeout_s=timeout)

    return make
