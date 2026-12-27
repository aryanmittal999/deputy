"""Policy engine: decides allow / ask / deny for every tool call, in code.

Why in code: a model can be confused or tricked by text it reads; an if-statement can't be
talked out of a rule. The executor calls check() before every action, whoever asked for it.

FAIL CLOSED: any problem inside the check (bad input, unknown risk class, an exception)
returns DENY, never allow.

Order of checks (each one numbered in _evaluate):
  1. kill switch on                         -> deny
  2. app on the never-list                  -> deny (wins even for watcher-created tasks)
  3. task came from a watcher, risk != read -> at least ask
  4. app rule for this risk class           -> use it
  5. no app -> risk defaults; app not listed -> unknown_app
  6. app listed but no rule for this risk   -> risk defaults
     (6b: website rule for browser tools; 6c: a connector's caution, e.g. an .html file -> ask)
  7. HARD FLOOR: send and irreversible are at least ask
     (7b: camera and microphone apps -> ask)
     (7c: scope lock, only for a task run by a brain (guarded) and only for act: no scope -> ask; once outside content
      has been read, a call outside the declared tools, sites or folders -> ask. It never allows anything.)
Steps 3-7 each propose a verdict and the STRICTEST one wins, so a later rule can only tighten,
never loosen (e.g. a watcher task hitting a per-risk "never" stays deny, not ask).
"""

from __future__ import annotations

import re

from .config import RISK_CLASSES, AppRiskRule, AppsCatalog, Permissions, RuleWord
from .kill_switch import KillSwitch
from .models import RISKS, SOURCES, Decision, Task, TaskScope, ToolCall, Verdict

_RANK: dict[str, int] = {"allow": 0, "ask": 1, "deny": 2}
_WORD_TO_VERDICT: dict[str, Verdict] = {"allow": "allow", "ask": "ask", "never": "deny"}
FLOOR_RISKS: frozenset[str] = frozenset({"send", "irreversible"})
# A connector's refusal "<code>: <why>" that is an ordinary expected answer, not a never-action: it gets its own
# rule name (shown in `stats`) and its message verbatim.
OWN_RULE_REFUSALS = frozenset({"password_field", "otp_field", "not_a_field", "disabled", "new_tab_page"})
# Calls with neither a site nor file paths can't be checked against a scope. Only these are covered by naming the tool.
SCOPE_BY_TOOL_ALONE = frozenset({"spotify.play", "spotify.control"})
_SCOPE_REASONS = {
    "none": "No plan was agreed for this task, so the user must approve this action.",
    "tool": "Outside content has been read and this tool is not in the plan.",
    "site": "Outside content has been read and this website is not in the plan.",
    "folder": "Outside content has been read and this touches something outside the planned folders.",
    "unchecked": "Outside content has been read and what this touches can't be checked against the plan.",
}
CAMERA_MIC_GROUP = "camera_mic"  # apps.yaml group; its members always ask, even for read


def _decision(verdict: Verdict, rule: str, reason: str) -> Decision:
    return Decision(verdict=verdict, rule=rule, reason=reason)


def _strictest(candidates: list[Decision]) -> Decision:
    """Most restrictive verdict wins; on a tie the earlier rule is reported."""
    best = candidates[0]
    for candidate in candidates[1:]:
        if _RANK[candidate.verdict] > _RANK[best.verdict]:
            best = candidate
    return best


class Policy:
    def __init__(self, permissions: Permissions, apps: AppsCatalog, kill_switch: KillSwitch) -> None:
        self._apps = apps
        self._kill = kill_switch
        self._defaults: dict[str, Verdict] = {
            risk: _WORD_TO_VERDICT[getattr(permissions.defaults, risk)] for risk in RISK_CLASSES
        }
        self._unknown_app: Verdict = _WORD_TO_VERDICT[permissions.unknown_app]
        self._camera_mic: frozenset[str] = frozenset(apps.groups.get(CAMERA_MIC_GROUP, []))
        self._app_patterns = [re.compile(p, re.IGNORECASE) for p in permissions.never_app_patterns]
        sites = permissions.sites
        self._site_defaults: dict[str, Verdict] = {
            "read": _WORD_TO_VERDICT[sites.read], "act": _WORD_TO_VERDICT[sites.act],
            "send": "ask", "irreversible": "ask",
        }
        self._site_rules: dict[str, dict[str, str]] = {
            host.strip().casefold(): {r: getattr(rule, r) for r in ("read", "act") if getattr(rule, r) is not None}
            for host, rule in sites.rules.items()
        }
        self._never_sites = [(group, domain) for group, domains in sites.never.items() for domain in domains]
        self._site_patterns = [re.compile(p, re.IGNORECASE) for p in sites.never_host_patterns]
        self._site_exceptions = {h.strip().casefold() for h in sites.pattern_exceptions}
        self._never: set[str] = set()
        self._rules: dict[str, dict[str, Verdict]] = {}
        for key, rule in permissions.apps.items():
            if rule == "never":
                self._never.add(key)  # block the group name itself too
            # A group expands to every app inside it.
            for member in apps.groups.get(key, [key]):
                self._add_rule(member, rule)

    def _add_rule(self, app: str, rule: RuleWord | AppRiskRule) -> None:
        if rule == "never":
            self._never.add(app)
            return
        if isinstance(rule, AppRiskRule):
            words = {r: getattr(rule, r) for r in RISK_CLASSES if getattr(rule, r) is not None}
        else:
            words = {r: rule for r in RISK_CLASSES}
        current = self._rules.setdefault(app, {})
        for risk, word in words.items():
            verdict = _WORD_TO_VERDICT[word]
            # If an app gets rules from both a group and its own line, the stricter one wins.
            if risk not in current or _RANK[verdict] > _RANK[current[risk]]:
                current[risk] = verdict

    # ------------------------------------------------------------- app helpers
    def canonical_app(self, name: str) -> str:
        """Key for an app named by key, package/exe or display name, in any case."""
        if not isinstance(name, str):
            raise TypeError(f"app must be a string, got {type(name).__name__}")
        return self._apps.resolve(name) or name.strip().casefold()

    def display_name(self, app: str) -> str:
        entry = self._apps.apps.get(app)
        return entry.display_name if entry else app

    def is_never_exact(self, app: str) -> bool:
        """Never-listed by apps.yaml/permissions.yaml names only (no patterns): used for window titles,
        so a browser tab titled "Python tutorial" isn't hidden."""
        if self.canonical_app(app) in self._never:
            return True
        return any(key in self._never for key in self._apps.matches(app))

    def never_pattern(self, app: str) -> str | None:
        """The never_app_patterns entry this app name matches, if any (e.g. "python" for "Python 3.13")."""
        for pattern in self._app_patterns:
            if pattern.search(app.strip()):
                return pattern.pattern
        return None

    def is_never(self, app: str) -> bool:
        """True if this name could mean ANY never-listed app, or matches a never pattern (fail closed)."""
        return self.is_never_exact(app) or self.never_pattern(app) is not None

    # ------------------------------------------------------------- site helpers
    def site_never_group(self, site: str) -> str | None:
        """Why a site is never-listed: its group, "pattern", or "internal" (not a plain web host)."""
        host = site.strip().casefold().rstrip(".")
        if not host or ":" in host or "/" in host or " " in host:
            return "internal"  # about:, chrome://, file:, extension pages: never through the browser tools
        for group, domain in self._never_sites:
            if host == domain or host.endswith("." + domain):
                return group
        if host not in self._site_exceptions and any(p.search(host) for p in self._site_patterns):
            return "pattern"
        return None

    def _site_rule(self, site: str, risk: str) -> tuple[str, Verdict] | None:
        """Tuned verdict for read/act on this host (most specific domain wins); None = use the defaults."""
        if risk not in ("read", "act"):
            return None  # send and irreversible are never tuned (hard floor)
        host = site.strip().casefold().rstrip(".")
        best: tuple[str, Verdict] | None = None
        for domain, words in self._site_rules.items():
            word = words.get(risk)
            if word is not None and (host == domain or host.endswith("." + domain)):
                if best is None or len(domain) > len(best[0]):
                    best = (domain, _WORD_TO_VERDICT[word])
        return best

    def is_never_site(self, site: str) -> bool:
        return self.site_never_group(site) is not None

    def allowed_apps(self, platform: str | None = None) -> list[str]:
        """App keys the brain may be offered: known, not never-listed, on the right platform."""
        return sorted(
            key for key, entry in self._apps.apps.items()
            if key not in self._never and (platform is None or entry.platform == platform)
        )

    # ------------------------------------------------------------------- scope
    def scope_gap(self, call: ToolCall, scope: TaskScope | None) -> str | None:
        """Which part of this call the scope does not cover: "none" (no scope), "tool", "site", "folder", "unchecked",
        or None when it is all covered. It says nothing about taint or the verdict."""
        if scope is None:
            return "none"
        if call.tool not in scope.tools:
            return "tool"
        if call.site is not None and not scope.covers_site(call.site):
            return "site"
        if not all(scope.covers_path(p) for p in call.paths):
            return "folder"
        if call.site is None and not call.paths and call.tool not in SCOPE_BY_TOOL_ALONE:
            return "unchecked"
        return None

    # ------------------------------------------------------------------- check
    def check(self, call: ToolCall, task: Task) -> Decision:
        """Decide one tool call. Never raises: any error becomes a deny."""
        return self.explain(call, task)[0]

    def explain(self, call: ToolCall, task: Task) -> tuple[Decision, list[str]]:
        """The decision plus every rule that was looked at, in order ("why").

        Runs nothing: a caller can use this to show which rule decides.
        """
        trace: list[str] = []
        try:
            decision = self._evaluate(call, task, trace)
        except Exception as exc:  # noqa: BLE001 - fail closed on anything at all
            decision = _decision(
                "deny", "policy_error",
                f"The permission check failed ({type(exc).__name__}), so I refused to be safe.",
            )
            trace.append(f"error while checking: {type(exc).__name__}: {exc} -> deny (fail closed)")
        return decision, trace

    def _evaluate(self, call: ToolCall, task: Task, trace: list[str]) -> Decision:
        # 1. Kill switch: everything stops, even bookkeeping tools.
        if self._kill.is_on():
            trace.append("1. kill switch: ON -> deny")
            return _decision("deny", "kill_switch", "Everything is stopped (the kill switch is on).")
        trace.append("1. kill switch: off")

        risk = call.risk
        if risk not in RISKS:
            return _decision("deny", "invalid_risk", f"Unknown risk class {risk!r}, so I refused.")
        if task.source not in SOURCES:
            return _decision("deny", "invalid_source", f"Unknown command source {task.source!r}, so I refused.")
        app = self.canonical_app(call.app) if call.app is not None else None

        # 2. Never-list: beats everything below, including watcher-created tasks. A name that
        #    could mean several apps is denied if ANY of them is never-listed.
        if call.app is not None and self.is_never_exact(call.app):
            blocked = app if app in self._never else sorted(k for k in self._apps.matches(call.app) if k in self._never)[0]
            trace.append(f"2. app never-list: {call.app!r} is {blocked!r} -> deny")
            return _decision(
                "deny", f"never:{blocked}",
                f"I'm not allowed to use {self.display_name(blocked)}: it is on the never-list.",
            )
        if call.app is not None and (pattern := self.never_pattern(call.app)) is not None:
            trace.append(f"2. app never-list: {call.app!r} matches the shell pattern {pattern!r} -> deny")
            return _decision(
                "deny", f"never_pattern:{pattern}",
                f"I'm not allowed to use {call.app}: it looks like a shell or system tool.",
            )
        trace.append(f"2. app never-list: {'no app' if call.app is None else repr(call.app) + ' not on it'}")
        # 2b. Site never-list (browser tools): banking, payments, passwords, account security, Claude.
        if call.site is not None:
            if not isinstance(call.site, str):
                raise TypeError("site must be a string")
            group = self.site_never_group(call.site)
            if group is not None:
                trace.append(f"2b. site never-list: {call.site} is in '{group}' -> deny")
                return _decision(
                    "deny", f"never_site:{group}",
                    f"I'm not allowed on {call.site}: it is on the never-list ({group}).",
                )
            trace.append(f"2b. site never-list: {call.site} not on it")

        # 2c. The connector says this particular call is refused outright (a "Pay now" button): never.
        if call.refuse:
            kind = call.refuse.split(":", 1)[0].strip() or "action"
            trace.append(f"2c. never action: {call.refuse} -> deny")
            if kind in OWN_RULE_REFUSALS:  # their own rule names; the message keeps its case
                text = call.refuse.split(":", 1)[1].strip()
                return _decision("deny", kind, text[:1].upper() + text[1:].rstrip(".") + ".")
            return _decision(
                "deny", f"never_action:{kind}",
                f"I won't do that ({call.refuse}). The user has to do this themselves.",
            )

        # Meta tools (agent.*) touch no device; they skip app rules but are still logged.
        if risk == "meta":
            if app is not None:
                return _decision("deny", "invalid_meta", "A bookkeeping tool must not target an app.")
            trace.append("meta tool: bookkeeping only -> allow")
            return _decision("allow", "meta", "Agent bookkeeping tool; no device is touched.")

        candidates: list[Decision] = []

        # 3. Event-source rule: a message or watcher is data, not an order from the user.
        if task.source == "event" and risk != "read":
            candidates.append(_decision(
                "ask", "event_source",
                "This came from a message or watcher, not from the user, so they must approve it.",
            ))
            trace.append("3. event source: came from a message/watcher -> at least ask")

        # 4-6. App rule, unknown app, or risk defaults. A website that the user has tuned (sites.rules) replaces the
        #      browser's own read/act rule: otherwise "firefox: act ask" would make every tuning pointless.
        #      (Never-listed sites were refused above; send and irreversible are never tuned.)
        tuned = self._site_rule(call.site, risk) if call.site is not None else None
        base = self._base_rule(app, risk)
        if tuned is None:
            candidates.append(base)
            trace.append(f"4-6. app rule: {base.rule} -> {base.verdict}")
        else:
            trace.append(f"4-6. app rule {base.rule} -> {base.verdict} is replaced by the user's rule for this site")

        # 6b. Site rule for browser tools: other sites read allow, act ask.
        if call.site is not None:
            if tuned is not None:
                host, verdict = tuned
                candidates.append(_decision(verdict, f"sites.rules.{host}.{risk}",
                                            f"The user's rule for {host} says '{verdict}' for '{risk}' actions."))
                trace.append(f"6b. site rule: sites.rules.{host}.{risk} -> {verdict}")
            else:
                candidates.append(_decision(
                    self._site_defaults[risk], f"sites.{risk}", f"Website rule for '{risk}' actions on {call.site}.",
                ))
                trace.append(f"6b. site rule: sites.{risk} -> {self._site_defaults[risk]}")

        # 6c. Caution from the connector: this particular call is riskier than the tool's class
        #     (an .html file can run code). Only ever tightens.
        if call.caution:
            candidates.append(_decision("ask", "caution", call.caution))
            trace.append(f"6c. caution from the connector: {call.caution} -> at least ask")

        # 7. Hard floor: nothing leaves the device or becomes irreversible without approval.
        if risk in FLOOR_RISKS:
            candidates.append(_decision(
                "ask", "hard_floor", f"'{risk}' actions always need the user's approval.",
            ))
            trace.append(f"7. hard floor: '{risk}' -> at least ask")

        # 7b. Camera and microphone apps always ask, even to read. In code, so a
        #     missing or edited rule can't turn it off.
        if app is not None and app in self._camera_mic:
            candidates.append(_decision(
                "ask", "camera_mic",
                f"{self.display_name(app)} can use the camera or microphone, so the user must approve every use.",
            ))
            trace.append("7b. camera/microphone app -> at least ask")

        # 7c. Scope lock (brain-run tasks only). Before anything has been read, a locked scope adds nothing.
        if task.guarded and risk == "act":
            gap = self.scope_gap(call, task.scope)
            if gap is not None and (gap == "none" or task.tainted):
                candidates.append(_decision("ask", f"scope:{gap}", _SCOPE_REASONS[gap]))
                trace.append(f"7c. scope lock: {gap} -> at least ask")
            elif gap is not None:
                trace.append(f"7c. scope lock: outside the plan ({gap}), but nothing outside has been read yet")
            else:
                trace.append("7c. scope lock: inside the plan")

        final = _strictest(candidates)
        trace.append(f"strictest wins: {final.rule} -> {final.verdict}")
        return final

    def _base_rule(self, app: str | None, risk: str) -> Decision:
        if app is None:
            # Tools that target no app (e.g. files.search) use the risk defaults.
            return _decision(self._defaults[risk], f"defaults.{risk}", f"Default rule for '{risk}' actions.")
        if app in self._rules:
            verdict = self._rules[app].get(risk)
            name = self.display_name(app)
            if verdict is not None:
                return _decision(verdict, f"apps.{app}.{risk}", f"The rule for {name} says '{verdict}' for '{risk}' actions.")
            return _decision(
                self._defaults[risk], f"defaults.{risk}",
                f"{name} has no rule for '{risk}' actions, so the default applies.",
            )
        return _decision(
            self._unknown_app, "unknown_app",
            f"'{app}' is not in my permission list, so I must check with the user.",
        )
