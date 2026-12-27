"""permissions.yaml: risk defaults, per-app rules, site rules and the word lists."""

from __future__ import annotations

import re
from typing import Any
from pydantic import Field, field_validator

from .base import REQUIRED_REDACTORS, Redactor, RuleWord, _Strict, _casefold_keys


# ------------------------------------------------------------- permissions.yaml
class RiskDefaults(_Strict):
    """Verdict per risk class when no app rule applies. All four are required: no silent gaps."""

    read: RuleWord
    act: RuleWord
    send: RuleWord
    irreversible: RuleWord


class AppRiskRule(_Strict):
    """Per-risk rule for one app; a risk left out falls back to the defaults."""

    read: RuleWord | None = None
    act: RuleWord | None = None
    send: RuleWord | None = None
    irreversible: RuleWord | None = None


_DOMAIN = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")


def _compile_all(patterns: list[str], what: str) -> list[str]:
    for pattern in patterns:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"bad {what} pattern {pattern!r}: {exc}") from exc
    return patterns


def _domain_groups(value: Any) -> Any:
    """group -> list of plain lower-case domains; anything else is an error."""
    value = _casefold_keys(value, "site group")
    if not isinstance(value, dict):
        return value
    out: dict[str, list[str]] = {}
    for group, domains in value.items():
        if not isinstance(domains, list) or not domains:
            raise ValueError(f"site group '{group}' must be a non-empty list of domains")
        clean = [str(d).strip().casefold().rstrip(".") for d in domains]
        bad = [d for d in clean if not _DOMAIN.match(d)]
        if bad:
            raise ValueError(f"site group '{group}' has entries that aren't plain domains: {bad}")
        out[group] = clean
    return out


class SiteRule(_Strict):
    """Per-site tuning for read/act only (e.g. example.com: {act: allow}). Send and irreversible can't be
    tuned: the hard floor in code keeps them at ask, and never-listed sites can't be tuned at all."""

    read: RuleWord | None = None
    act: RuleWord | None = None


def _word_list(value: Any) -> Any:
    """Lower-case, trimmed, no empty words."""
    if isinstance(value, list):
        return [" ".join(str(w).casefold().split()) for w in value if str(w).strip()]
    return value


class SiteActionWords(_Strict):
    """Words that count only on one site (e.g. videos.example: money "join"), and words to ignore there."""

    money: list[str] = Field(default_factory=list)
    send: list[str] = Field(default_factory=list)
    irreversible: list[str] = Field(default_factory=list)
    ignore: list[str] = Field(default_factory=list)  # exceptions to the patterns

    _clean = field_validator("money", "send", "irreversible", "ignore", mode="before")(_word_list)


class ActionWords(_Strict):
    """Whole words on BUTTONS and form submits (not links) that make a click riskier.

    money -> refused (never_action:money); irreversible/send -> the call's risk is raised.
    """

    money: list[str] = Field(default_factory=list)
    irreversible: list[str] = Field(default_factory=list)
    send: list[str] = Field(default_factory=list)
    # Harmless phrases that contain a word above ("apply filters"): removed from the text before matching.
    ignore: list[str] = Field(default_factory=list)
    # Money words also count on LINKS (whole words, short link text only); send/irreversible stay buttons-only.
    # A link whose address has one of these path segments (/checkout, /pay, /payment, /buy) is money too.
    money_link_paths: list[str] = Field(default_factory=list)
    sites: dict[str, SiteActionWords] = Field(default_factory=dict)  # host (and its subdomains) -> words

    _clean = field_validator("money", "irreversible", "send", "ignore", mode="before")(_word_list)

    @field_validator("sites", mode="before")
    @classmethod
    def _site_keys(cls, value: Any) -> Any:
        return _casefold_keys(value, "site")


class SitesPolicy(_Strict):
    """Website rules for the browser connector. Required: no silent "allow all"."""

    read: RuleWord = "allow"  # any site not on the never-list
    act: RuleWord = "ask"
    rules: dict[str, SiteRule] = Field(default_factory=dict)  # per-site read/act tuning (never sites excluded)
    # Links that only bounce you on to the real page (Google's /url, t.co, mail trackers): after a click on one,
    # the redirect guard judges by where the page finally lands (never a protected site), not by the link's host.
    # An entry is "host" or "host/path"; prefixes match host names that start that way (links.example.com).
    redirectors: list[str] = Field(default_factory=list)
    redirector_prefixes: list[str] = Field(default_factory=list)
    never: dict[str, list[str]]  # group -> domains; a domain also covers its subdomains
    never_host_patterns: list[str] = Field(default_factory=list)  # regex on the host, e.g. "bank"
    pattern_exceptions: list[str] = Field(default_factory=list)  # hosts the patterns must not block

    @field_validator("never", mode="before")
    @classmethod
    def _domains(cls, value: Any) -> Any:
        return _domain_groups(value)

    @field_validator("never_host_patterns")
    @classmethod
    def _patterns(cls, value: list[str]) -> list[str]:
        return _compile_all(value, "host")


class Permissions(_Strict):
    defaults: RiskDefaults
    unknown_app: RuleWord = "ask"
    apps: dict[str, RuleWord | AppRiskRule] = Field(default_factory=dict)
    # Fail-safe: an app NAME matching any of these is never-listed, even if apps.yaml doesn't know
    # it (e.g. "Python 3.13", "Anaconda Powershell Prompt"). Not applied to window titles.
    never_app_patterns: list[str] = Field(default_factory=list)
    sites: SitesPolicy
    actions: ActionWords = Field(default_factory=ActionWords)
    redact: list[Redactor] = Field(default_factory=lambda: list(REQUIRED_REDACTORS))
    @field_validator("never_app_patterns")
    @classmethod
    def _app_patterns(cls, value: list[str]) -> list[str]:
        return _compile_all(value, "app name")

    @field_validator("apps", mode="before")
    @classmethod
    def _app_keys(cls, value: Any) -> Any:
        return _casefold_keys(value, "app")

    @field_validator("redact")
    @classmethod
    def _required_redactors(cls, value: list[Redactor]) -> list[Redactor]:
        """OTP and card redaction can't be switched off by editing a file."""
        missing = [r for r in REQUIRED_REDACTORS if r not in value]
        if missing:
            raise ValueError(f"redact must include {missing}; they cannot be turned off")
        return value
