"""Reading the config files from disk and turning them into an AgentConfig."""

from __future__ import annotations

from pathlib import Path
from typing import Any
import yaml
from pydantic import ValidationError

from .base import CONFIG_FILES, ConfigError, DEFAULT_CONFIG_DIR
from .agent_config import AgentConfig


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        raise ConfigError(f"Missing config file: {path}; the agent will not start.")
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name} is not valid YAML; the agent will not start:\n{exc}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name} must be a mapping at the top level; the agent will not start.")
    return data


def _format(exc: ValidationError) -> str:
    lines = []
    for err in exc.errors():
        loc = [str(p) for p in err["loc"]]
        where = f"{loc[0]}.yaml" if loc and loc[0] in CONFIG_FILES else "config"
        field = ".".join(loc[1:])
        lines.append(f"  {where}{' -> ' + field if field else ''}: {err['msg']}")
    return "\n".join(lines)


def load_config(config_dir: Path | str | None = None) -> AgentConfig:
    """Read and validate all config files. Raises ConfigError (never returns a partial config)."""
    folder = Path(config_dir) if config_dir is not None else DEFAULT_CONFIG_DIR
    raw = {name: _read_yaml(folder / f"{name}.yaml") for name in CONFIG_FILES}
    try:
        cfg = AgentConfig(**raw)
    except ValidationError as exc:
        raise ConfigError(f"Invalid config in {folder}; the agent will not start:\n{_format(exc)}") from exc
    return cfg
