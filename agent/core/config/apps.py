"""apps.yaml: the app catalogue and its groups."""

from __future__ import annotations

from typing import Any
from pydantic import Field, PrivateAttr, field_validator, model_validator

from .base import Platform, _Strict, _casefold_keys


# -------------------------------------------------------------------- apps.yaml
class AppEntry(_Strict):
    platform: Platform
    target: str = Field(min_length=1)  # Windows exe or API name
    display_name: str = Field(min_length=1)
    launch: str | None = None  # Windows: what to open if it differs from target (e.g. "spotify:")
    aliases: list[str] = Field(default_factory=list)  # other names it goes by (Start menu, other exes)


class AppsCatalog(_Strict):
    apps: dict[str, AppEntry]
    groups: dict[str, list[str]] = Field(default_factory=dict)
    _index: dict[str, set[str]] = PrivateAttr(default_factory=dict)

    @field_validator("apps", mode="before")
    @classmethod
    def _app_keys(cls, value: Any) -> Any:
        return _casefold_keys(value, "app")

    @field_validator("groups", mode="before")
    @classmethod
    def _group_keys(cls, value: Any) -> Any:
        value = _casefold_keys(value, "group")
        if isinstance(value, dict):
            value = {
                k: [str(m).strip().casefold() for m in v] if isinstance(v, list) else v
                for k, v in value.items()
            }
        return value

    @model_validator(mode="after")
    def _check_and_index(self) -> AppsCatalog:
        for group, members in self.groups.items():
            if group in self.apps:
                raise ValueError(f"group '{group}' has the same name as an app")
            if not members:
                raise ValueError(f"group '{group}' is empty")
            unknown = [m for m in members if m not in self.apps]
            if unknown:
                raise ValueError(f"group '{group}' lists apps not defined above: {unknown}")
        # Aliases (key, package/exe, display name) may be shared, e.g. the same
        # name on two platforms. Callers decide what to do when a name matches more than one app.
        index: dict[str, set[str]] = {}
        for key, entry in self.apps.items():
            for alias in {key, entry.target.casefold(), entry.display_name.casefold(),
                          *(a.strip().casefold() for a in entry.aliases)}:
                index.setdefault(alias, set()).add(key)
        self._index = index
        return self

    def matches(self, name: str) -> set[str]:
        """Every app key this name could mean (by key, package/exe or display name, any case).

        "Firefox.exe" also tries "firefox", so a process name finds its app.
        """
        norm = name.strip().casefold()
        found = set(self._index.get(norm, set()))
        if not found and norm.endswith(".exe"):
            found = set(self._index.get(norm[:-4], set()))
        return found

    def resolve(self, name: str) -> str | None:
        """The one app this name means: an exact key wins, else a unique alias; None if unknown or ambiguous."""
        norm = name.strip().casefold()
        if norm in self.apps:
            return norm
        found = self.matches(norm)
        return found.pop() if len(found) == 1 else None
