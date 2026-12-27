"""Everything together: AgentConfig, the checked whole of the two rule files."""

from __future__ import annotations

from pydantic import model_validator

from .base import _Strict
from .permissions import Permissions
from .apps import AppsCatalog


# ------------------------------------------------------------------- everything
class AgentConfig(_Strict):
    permissions: Permissions
    apps: AppsCatalog

    @model_validator(mode="after")
    def _permissions_name_real_apps(self) -> AgentConfig:
        """A typo like 'bnak_app: never' would silently protect nothing, so it is an error."""
        known = set(self.apps.apps) | set(self.apps.groups)
        unknown = sorted(k for k in self.permissions.apps if k not in known)
        if unknown:
            raise ValueError(f"permissions.yaml names apps that are not in apps.yaml: {unknown}")
        if not self.permissions.actions.money:
            raise ValueError("permissions.yaml needs actions.money (the pay/buy/book words): without it "
                             "money buttons would not be refused")
        return self
