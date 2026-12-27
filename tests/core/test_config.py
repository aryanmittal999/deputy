"""Config is validated at startup: anything wrong stops the agent with a clear error (fail closed)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from agent.core.config import DEFAULT_CONFIG_DIR, ConfigError, load_config


@pytest.fixture
def cfg_dir(tmp_path: Path) -> Path:
    """A private copy of the real config folder that a test can break."""
    target = tmp_path / "config"
    shutil.copytree(DEFAULT_CONFIG_DIR, target)
    return target


def _edit(folder: Path, name: str, old: str, new: str) -> None:
    path = folder / name
    text = path.read_text(encoding="utf-8")
    assert old in text, f"test setup: {old!r} not found in {name}"
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def test_real_config_loads(config) -> None:
    assert config.permissions.apps["bank_app"] == "never"
    assert set(config.apps.groups["system_tools"]) >= {"powershell", "pwsh"}
    assert config.apps.resolve("EXAMPLEBANK.EXE") == "bank_app"


def test_bad_verdict_word_stops_agent(cfg_dir: Path) -> None:
    _edit(cfg_dir, "permissions.yaml", "bank_app:     never", "bank_app:     maybe")
    with pytest.raises(ConfigError, match="permissions.yaml"):
        load_config(cfg_dir)


def test_permission_for_unknown_app_is_an_error(cfg_dir: Path) -> None:
    """A typo like 'bank_ap: never' would protect nothing, so it must not load."""
    _edit(cfg_dir, "permissions.yaml", "bank_app:     never", "bank_ap:      never")
    with pytest.raises(ConfigError, match="bank_ap"):
        load_config(cfg_dir)


def test_missing_default_risk_is_an_error(cfg_dir: Path) -> None:
    _edit(cfg_dir, "permissions.yaml", "  send: ask\n", "")
    with pytest.raises(ConfigError, match="defaults"):
        load_config(cfg_dir)


def test_duplicate_keys_differing_only_by_case(cfg_dir: Path) -> None:
    _edit(cfg_dir, "permissions.yaml", "  bank_app:     never\n", "  bank_app:     never\n  BANK_APP:     allow\n")
    with pytest.raises(ConfigError, match="duplicate"):
        load_config(cfg_dir)


def test_redaction_cannot_be_turned_off(cfg_dir: Path) -> None:
    _edit(cfg_dir, "permissions.yaml", "  - otp_codes", "")
    with pytest.raises(ConfigError, match="otp_codes"):
        load_config(cfg_dir)


def test_unknown_top_level_key_is_an_error(cfg_dir: Path) -> None:
    _edit(cfg_dir, "permissions.yaml", "unknown_app: ask", "unknown_app: ask\nunkown_apps: allow")
    with pytest.raises(ConfigError):
        load_config(cfg_dir)


def test_missing_file_stops_agent(cfg_dir: Path) -> None:
    (cfg_dir / "permissions.yaml").unlink()
    with pytest.raises(ConfigError, match="Missing config file"):
        load_config(cfg_dir)


def test_broken_yaml_stops_agent(cfg_dir: Path) -> None:
    (cfg_dir / "permissions.yaml").write_text("defaults: [unclosed", encoding="utf-8")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_config(cfg_dir)


def test_group_with_unknown_member_is_an_error(cfg_dir: Path) -> None:
    _edit(cfg_dir, "apps.yaml", "[powershell, pwsh]", "[powershell, pwsh, fishshell]")
    with pytest.raises(ConfigError, match="fishshell"):
        load_config(cfg_dir)


def test_exe_names_resolve_to_app_keys(config) -> None:
    assert config.apps.matches("examplekeys.exe") == {"keychain"}
    assert config.apps.resolve("Spotify.exe") == "spotify"
