"""Load and validate the rule files once, at startup.

Why: the policy engine is only as safe as its config. A missing file, a typo'd verdict, or a
permission rule for an app that doesn't exist must stop the agent with a clear message
(fail closed) instead of letting it run with a half-loaded policy."""

from __future__ import annotations

from .agent_config import AgentConfig
from .apps import AppEntry, AppsCatalog
from .base import (CONFIG_FILES, ConfigError, DEFAULT_CONFIG_DIR, Platform, REQUIRED_REDACTORS, RISK_CLASSES, Redactor, RiskClass,
                   RuleWord)
from .loading import load_config
from .permissions import ActionWords, AppRiskRule, Permissions, RiskDefaults, SiteActionWords, SiteRule, SitesPolicy
