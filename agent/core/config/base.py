"""What every config file shape shares: the file names, the risk vocabulary, ConfigError and the strict base model."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict


DEFAULT_CONFIG_DIR = Path(__file__).resolve().parent.parent.parent / "config"


CONFIG_FILES: tuple[str, ...] = ("permissions", "apps")

RiskClass = Literal["read", "act", "send", "irreversible"]

RISK_CLASSES: tuple[RiskClass, ...] = ("read", "act", "send", "irreversible")

RuleWord = Literal["allow", "ask", "never"]

Platform = Literal["windows", "api"]

Redactor = Literal["otp_codes", "card_numbers", "payment_refs"]

REQUIRED_REDACTORS: tuple[Redactor, ...] = ("otp_codes", "card_numbers", "payment_refs")


class ConfigError(Exception):
    """The config can't be trusted, so the agent must not start."""


class _Strict(BaseModel):
    """Base for config models: unknown keys are errors, so a typo can't be silently ignored."""

    model_config = ConfigDict(extra="forbid")


def _casefold_keys(value: Any, what: str) -> Any:
    """Lower-case mapping keys and reject duplicates like 'BANK' + 'bank' (keys are case-insensitive)."""
    if not isinstance(value, dict):
        return value  # let pydantic report the wrong type
    out: dict[str, Any] = {}
    for key, item in value.items():
        norm = str(key).strip().casefold()
        if not norm:
            raise ValueError(f"empty {what} key")
        if norm in out:
            raise ValueError(f"duplicate {what} key '{norm}' (keys are case-insensitive)")
        out[norm] = item
    return out
