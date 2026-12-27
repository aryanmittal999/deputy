"""One test per policy rule, against the REAL permissions.yaml and apps.yaml.

If someone edits the config in a way that weakens a guard rule, a test here fails.
"""

from __future__ import annotations

import pytest

from agent.core.config import AppsCatalog, Permissions, RiskDefaults, load_config
from agent.core.kill_switch import KillSwitch
from agent.core.models import ToolCall
from agent.core.policy import Policy

_REAL = load_config()
NEVER_GROUP_MEMBERS = [m for g in ("system_tools", "ai_assistants") for m in _REAL.apps.groups[g]]
NEVER_APPS = ["bank_app", "keychain", *NEVER_GROUP_MEMBERS]
RISKS = ["read", "act", "send", "irreversible"]


def call(tool: str = "app.open", risk: str = "act", app: str | None = None, **args: object) -> ToolCall:
    return ToolCall(tool=tool, args=args, app=app, risk=risk)


# ------------------------------------------------------------ 2. never-list
def test_bank_app_denied(policy, task_factory) -> None:
    d = policy.check(call(app="bank_app"), task_factory())
    assert d.verdict == "deny"
    assert d.rule == "never:bank_app"
    assert "Example Bank" in d.reason


@pytest.mark.parametrize("member", NEVER_APPS)
@pytest.mark.parametrize("risk", RISKS)
def test_every_never_app_denied_for_every_risk(policy, task_factory, member: str, risk: str) -> None:
    assert policy.check(call(app=member, risk=risk), task_factory()).verdict == "deny"


@pytest.mark.parametrize("member", NEVER_GROUP_MEMBERS)
def test_every_never_group_member_denied(policy, task_factory, member: str) -> None:
    assert policy.check(call(app=member, risk="read"), task_factory()).verdict == "deny"


def test_group_name_itself_is_denied(policy, task_factory) -> None:
    assert policy.check(call(app="system_tools"), task_factory()).verdict == "deny"


@pytest.mark.parametrize("risk", RISKS)
def test_never_list_beats_watcher_created_task(policy, task_factory, risk: str) -> None:
    d = policy.check(call(app="bank_app", risk=risk), task_factory(source="event"))
    assert (d.verdict, d.rule) == ("deny", "never:bank_app")


@pytest.mark.parametrize("name", ["BANK_APP", "Bank_App", "  bank_app ", "examplebank.exe", "Example Bank", "KeyChain", "Example Passwords"])
def test_app_keys_are_case_insensitive_and_aliases_resolve(policy, task_factory, name: str) -> None:
    assert policy.check(call(app=name), task_factory()).verdict == "deny"


def test_case_insensitive_for_allowed_apps_too(policy, task_factory) -> None:
    d = policy.check(call(tool="desk.tap", app="FireFox", risk="act"), task_factory())
    assert (d.verdict, d.rule) == ("ask", "apps.firefox.act")


# ------------------------------------------------------------ 1. kill switch
@pytest.mark.parametrize(
    "c",
    [
        call(tool="spotify.control", app="spotify", risk="act"),
        call(tool="desk.list", risk="read"),
        call(tool="agent.finish", risk="meta"),
        call(tool="desk.read", app="firefox", risk="read"),
    ],
)
def test_kill_switch_denies_everything(policy, kill_switch, task_factory, c: ToolCall) -> None:
    kill_switch.trip("stop")
    d = policy.check(c, task_factory())
    assert (d.verdict, d.rule) == ("deny", "kill_switch")


def test_kill_switch_reset_restores(policy, kill_switch, task_factory) -> None:
    kill_switch.trip()
    kill_switch.reset()
    assert policy.check(call(tool="spotify.control", app="spotify"), task_factory()).verdict == "allow"


# ------------------------------------------------------------ 3. event source
def test_watcher_task_act_asks(policy, task_factory) -> None:
    d = policy.check(call(tool="spotify.control", app="spotify", risk="act"), task_factory(source="event"))
    assert (d.verdict, d.rule) == ("ask", "event_source")


def test_watcher_task_read_is_allowed(policy, task_factory) -> None:
    d = policy.check(call(tool="desk.read", app="firefox", risk="read"), task_factory(source="event"))
    assert d.verdict == "allow"


def test_watcher_cannot_loosen_a_per_risk_never(task_factory) -> None:
    """Strictest wins: a watcher task hitting a per-risk 'never' stays deny, not ask."""
    perms = Permissions(sites=_REAL.permissions.sites,
        defaults=RiskDefaults(read="allow", act="allow", send="ask", irreversible="ask"),
        apps={"firefox": {"read": "allow", "act": "never"}},
    )
    pol = Policy(perms, _REAL.apps, KillSwitch())
    d = pol.check(call(app="firefox", risk="act"), task_factory(source="event"))
    assert (d.verdict, d.rule) == ("deny", "apps.firefox.act")


# ------------------------------------------------------------ 4. app rules
def test_browser_act_asks(policy, task_factory) -> None:
    d = policy.check(call(tool="desk.tap", app="firefox", risk="act"), task_factory())
    assert (d.verdict, d.rule) == ("ask", "apps.firefox.act")


def test_browser_read_allowed(policy, task_factory) -> None:
    assert policy.check(call(tool="desk.read", app="firefox", risk="read"), task_factory()).verdict == "allow"


def test_spotify_act_allowed(policy, task_factory) -> None:
    d = policy.check(call(tool="spotify.control", app="spotify", risk="act"), task_factory())
    assert (d.verdict, d.rule) == ("allow", "apps.spotify.act")


def test_app_listed_without_rule_for_risk_uses_default(policy, task_factory) -> None:
    d = policy.check(call(tool="meeting.book", app="firefox", risk="irreversible"), task_factory())
    assert (d.verdict, d.rule) == ("ask", "defaults.irreversible")


# ------------------------------------------------------------ 5. unknown app / no app
def test_unknown_app_asks(policy, task_factory) -> None:
    d = policy.check(call(app="some_new_game", risk="read"), task_factory())
    assert (d.verdict, d.rule) == ("ask", "unknown_app")


@pytest.mark.parametrize("risk, expected", [("read", "allow"), ("act", "allow"), ("send", "ask"), ("irreversible", "ask")])
def test_no_app_tool_uses_risk_defaults(policy, task_factory, risk: str, expected: str) -> None:
    d = policy.check(call(tool="desk.list", risk=risk), task_factory())
    assert d.verdict == expected
    assert d.rule == f"defaults.{risk}"


# ------------------------------------------------------------ 7. hard floor
@pytest.mark.parametrize("risk", ["send", "irreversible"])
def test_allowed_app_send_and_irreversible_hit_hard_floor(policy, task_factory, risk: str) -> None:
    """permissions.yaml says spotify: allow, but send/irreversible still need approval."""
    d = policy.check(call(app="spotify", risk=risk), task_factory())
    assert (d.verdict, d.rule) == ("ask", "hard_floor")


def test_allowed_app_act_allowed(policy, task_factory) -> None:
    assert policy.check(call(app="spotify", risk="act"), task_factory()).verdict == "allow"


def test_hard_floor_beats_a_permissive_config(task_factory) -> None:
    perms = Permissions(defaults=RiskDefaults(read="allow", act="allow", send="allow", irreversible="allow"),
                        sites=_REAL.permissions.sites)
    pol = Policy(perms, _REAL.apps, KillSwitch())
    for risk in ("send", "irreversible"):
        d = pol.check(call(tool="meeting.book", risk=risk), task_factory())
        assert (d.verdict, d.rule) == ("ask", "hard_floor")


# ------------------------------------------------------------ meta
def test_meta_tool_allowed(policy, task_factory) -> None:
    d = policy.check(call(tool="agent.finish", risk="meta"), task_factory(source="event"))
    assert (d.verdict, d.rule) == ("allow", "meta")


def test_meta_tool_with_app_denied(policy, task_factory) -> None:
    assert policy.check(call(tool="agent.finish", risk="meta", app="firefox"), task_factory()).verdict == "deny"


# ------------------------------------------------------------ fail closed
def test_exception_inside_check_denies(policy, task_factory, monkeypatch) -> None:
    def boom(_name: str) -> str:
        raise RuntimeError("config exploded")

    monkeypatch.setattr(policy, "canonical_app", boom)
    d = policy.check(call(tool="spotify.control", app="spotify"), task_factory())
    assert (d.verdict, d.rule) == ("deny", "policy_error")


def test_unknown_risk_class_denies(policy, task_factory) -> None:
    bad = ToolCall.model_construct(tool="desk.tap", args={}, app=None, risk="explode")  # skips validation
    assert policy.check(bad, task_factory()).rule == "invalid_risk"


def test_non_string_app_denies(policy, task_factory) -> None:
    bad = ToolCall.model_construct(tool="app.open", args={}, app=123, risk="act")
    assert policy.check(bad, task_factory()).verdict == "deny"


def test_missing_task_denies(policy) -> None:
    assert policy.check(call(tool="spotify.control", app="spotify"), None).verdict == "deny"  # type: ignore[arg-type]


# ------------------------------------------------------------ helpers used by the catalogue
def test_allowed_apps_excludes_never_list(policy) -> None:
    allowed = policy.allowed_apps("windows")
    assert "spotify" in allowed
    assert not {"bank_app", "keychain", "powershell", "pwsh", "vscode", "claude", "chatgpt"} & set(allowed)


def test_groups_and_own_line_merge_strictest() -> None:
    apps = AppsCatalog(
        apps={"a": {"platform": "windows", "target": "pkg.a", "display_name": "A"}},
        groups={"g": ["a"]},
    )
    perms = Permissions(sites=_REAL.permissions.sites,
        defaults=RiskDefaults(read="allow", act="allow", send="ask", irreversible="ask"),
        apps={"a": "allow", "g": {"act": "ask"}},
    )
    pol = Policy(perms, apps, KillSwitch())
    from agent.core.models import Command, Task

    task = Task.from_command(Command(text="x", source="text"), kind="planned")
    assert pol.check(call(app="a", risk="act"), task).verdict == "ask"
    assert pol.check(call(app="a", risk="read"), task).verdict == "allow"
