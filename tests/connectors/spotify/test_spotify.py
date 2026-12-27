"""Spotify connector: CLI first and verified, media keys as fallback, opens Spotify if closed."""

from __future__ import annotations

import pytest

from agent.connectors.base import Catalogue, ToolError
from agent.connectors.spotify import SpotifyConnector, title_is_paused
from agent.core.executor import Executor
from agent.core.focus import FocusGuard
from tests.fakes import FakeApprover, FakeSpotifyCli, no_sleep


class Window:
    """Fake Spotify window title; media keys change it like the real app would."""

    def __init__(self, title: str | None = "Spotify Premium") -> None:
        self.title = title
        self.keys: list[str] = []
        self.opened = 0
        self.react = True

    def get(self) -> str | None:
        return self.title

    def key(self, name: str) -> None:
        self.keys.append(name)
        if not self.react:
            return
        if name == "play_pause":
            self.title = "Mira Stone - Glass Harbor" if title_is_paused(self.title) else "Spotify Premium"
        elif name == "next":
            self.title = "Mira Stone - Paper Kite"

    def open(self) -> None:
        self.opened += 1
        self.title = "Spotify Premium"


def make(cli=None, window: Window | None = None, focus: FocusGuard | None = None) -> SpotifyConnector:
    window = window or Window()
    return SpotifyConnector(cli=cli, window_title=window.get, media_key=window.key, open_spotify=window.open,
                            focus_guard=focus, sleep=no_sleep, verify_s=1.0, startup_s=3.0)


# ------------------------------------------------------------ CLI route
@pytest.mark.parametrize("action, expect", [("next", "Paper Kite"), ("play", "(playing)"), ("previous", "Paper Kite")])
async def test_cli_actions_are_verified(action: str, expect: str) -> None:
    out = await make(FakeSpotifyCli()).call("spotify.control", {"action": action})
    assert out.startswith(f"verified {action}")
    assert expect in out


async def test_cli_pause_is_explicit_not_a_toggle() -> None:
    cli = FakeSpotifyCli()
    cli.playing = True
    out = await make(cli).call("spotify.control", {"action": "pause"})
    assert out.startswith("verified pause") and "(paused)" in out
    assert ("pause",) in cli.calls


async def test_unchanged_player_is_reported_not_verified() -> None:
    out = await make(FakeSpotifyCli(sticky=True)).call("spotify.control", {"action": "next"})
    assert out.startswith("NOT verified")


async def test_cli_failure_falls_back_to_media_keys() -> None:
    window = Window("Mira Stone - Glass Harbor")
    out = await make(FakeSpotifyCli(fail={"next"}), window).call("spotify.control", {"action": "next"})
    assert window.keys == ["next"]
    assert out.startswith("verified next") and "used media keys" in out


async def test_media_keys_only_when_no_cli() -> None:
    window = Window("Spotify Premium")
    assert (await make(None, window).call("spotify.control", {"action": "pause"})).startswith("already paused")
    assert window.keys == []
    out = await make(None, window).call("spotify.control", {"action": "play"})
    assert out.startswith("verified play") and window.keys == ["play_pause"]


async def test_media_key_that_spotify_ignored_is_not_verified() -> None:
    window = Window("Mira Stone - Glass Harbor")
    window.react = False  # e.g. another player took the key
    out = await make(None, window).call("spotify.control", {"action": "next"})
    assert out.startswith("NOT verified")


async def test_play_query_searches_plays_and_verifies() -> None:
    cli = FakeSpotifyCli()
    out = await make(cli).call("spotify.play", {"query": "paper"})
    assert out == "verified: playing Paper Kite — Mira Stone"
    assert ("play", "spotify:track:B") in cli.calls


async def test_play_query_needs_the_cli() -> None:
    with pytest.raises(ToolError, match="spotify_cli"):
        await make(None).call("spotify.play", {"query": "paper"})


async def test_now_playing() -> None:
    out = await make(FakeSpotifyCli()).call("spotify.now_playing", {})
    assert out == "Glass Harbor — Mira Stone, Lee Park (paused) spotify:track:A"


# ------------------------------------------------------------ Spotify closed
async def test_closed_spotify_is_opened_first() -> None:
    window = Window(None)
    out = await make(FakeSpotifyCli(), window).call("spotify.control", {"action": "play"})
    assert window.opened == 1
    assert out.startswith("verified play")


async def test_closed_spotify_and_busy_user_asks_instead() -> None:
    window = Window(None)
    busy = FocusGuard(lambda: 0.0, quiet_s=10, max_wait_s=0, sleep=no_sleep)
    with pytest.raises(ToolError, match="needs_screen"):
        await make(FakeSpotifyCli(), window, busy).call("spotify.control", {"action": "play"})
    assert window.opened == 0


# ------------------------------------------------------------ end to end
def test_bad_action_is_refused_before_anything() -> None:
    with pytest.raises(ToolError):
        make(FakeSpotifyCli()).prepare("spotify.control", {"action": "louder"})


async def test_skip_runs_through_executor_and_is_verified(policy, activity, kill_switch, config, task_factory) -> None:
    cli = FakeSpotifyCli()
    cat = Catalogue()
    cat.register(make(cli))
    ex = Executor(catalogue=cat, policy=policy, approver=FakeApprover("rejected"), activity=activity,
                  kill_switch=kill_switch, redact_kinds=config.permissions.redact, approval_timeout_s=1)
    step = await ex.run("spotify.control", {"action": "next"}, task_factory(kind="rule"), "skip the song")
    assert (step.decision.verdict, step.decision.rule) == ("allow", "apps.spotify.act")
    assert step.observation.startswith("verified next")
