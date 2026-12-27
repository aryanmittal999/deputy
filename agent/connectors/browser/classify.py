"""Judging page elements: which clicks could spend money, send something, or delete.

Pure Python, no browser: the browser only REPORTS what an element looks like (tag, role, text, label,
type, link target); every decision is made here, from the word lists in permissions.yaml.

- Whole words and phrases only: "Books" is not "book", "Postgraduate" is not "post".
- Send and delete words: buttons and form submits only (not ordinary links or navigation).
- Money words: buttons AND links, whole words, link text of at most 5 words (a headline that
  happens to contain "rent" is not a Rent button). A link whose address has a /checkout, /pay, /payment or
  /buy path segment is money too.
- Classification only ever RAISES a call's risk or refuses it; it never lowers anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from agent.core.config import ActionWords

Kind = Literal["normal", "money", "irreversible", "send", "password", "otp", "file"]

_BUTTON_ROLES = frozenset({"button", "menuitem", "menuitemradio", "menuitemcheckbox", "option"})
_BUTTON_INPUTS = frozenset({"submit", "button", "image", "reset"})
_OTP_HINT = re.compile(r"one[- ]?time|\botp\b|verification code|security code|passcode|2fa|authenticator", re.I)
_PASS_HINT = re.compile(r"(?<![a-z])(password|passwd|pwd|pass)(?![a-z])", re.I)


@dataclass(frozen=True)
class Classification:
    kind: Kind
    matched: str | None = None  # the word or phrase that decided it

    def describe(self) -> str:
        return self.kind if self.matched is None else f"{self.kind} ({self.matched!r})"


_GENERATED_ID = re.compile(r"^:[0-9a-z_-]+$|^(?:ember|react|radix|mui|headlessui)[-_:]?[\w:-]*\d|^rc[-_:][\w:-]*\d|"
                           r"^[0-9a-f]{8,}(?:-[0-9a-f]{2,})*$|^[a-z]{1,4}[-_]?\d{4,}$", re.I)


def looks_generated(text: Any) -> bool:
    """A site's own generated id (':1aa', React/Ember/Radix ids, uuids, hashes): never used as a label."""
    return bool(_GENERATED_ID.search(str(text or "").strip()))


def _norm(text: Any) -> str:
    """Lower-case, punctuation to spaces, one space between words."""
    return " ".join(re.sub(r"[^\w]+", " ", str(text or "").casefold()).split())


def _contains(text: str, phrase: str) -> bool:
    return bool(text) and re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", text) is not None


def _is_field(tag: str, kind: str) -> bool:
    """A box the user types into (its value is what was typed, never its name). Button-type inputs are not."""
    return tag == "textarea" or (tag == "input" and kind not in _BUTTON_INPUTS)


def is_button(el: dict[str, Any]) -> bool:
    """A real button or form submit. Ordinary links (<a href>) are navigation, not buttons."""
    tag = str(el.get("tag", "")).casefold()
    role = str(el.get("role", "")).casefold()
    kind = str(el.get("type", "")).casefold()
    if el.get("submit"):
        return True
    if tag == "button" or role in _BUTTON_ROLES:
        return True
    return tag == "input" and kind in _BUTTON_INPUTS


def _site_words(words: ActionWords, site: str) -> list[Any]:
    host = site.strip().casefold().rstrip(".")
    return [w for domain, w in words.sites.items() if host == domain or host.endswith("." + domain)]


def classify(el: dict[str, Any], site: str, words: ActionWords) -> Classification:
    """What kind of element is this, for the policy? Fields get their own kinds; buttons get a risk kind."""
    tag = str(el.get("tag", "")).casefold()
    kind = str(el.get("type", "")).casefold()
    if tag == "input" and kind == "password":
        return Classification("password")
    if tag == "input" and kind == "file":
        return Classification("file")
    if tag in ("input", "textarea") or el.get("editable"):
        hint = " ".join(str(el.get(k, "")) for k in ("name", "label", "placeholder", "id"))
        autocomplete = str(el.get("autocomplete", "")).casefold()
        if autocomplete == "one-time-code" or _OTP_HINT.search(hint):
            return Classification("otp")
        # a password field the page turned into plain text ("show password"): still a password field
        if tag in ("input", "textarea") and (el.get("secret") is True or "password" in autocomplete
                                             or _PASS_HINT.search(hint)):
            return Classification("password")
    keys = ("text", "label") if _is_field(tag, kind) else ("text", "label", "value")
    texts = [t for t in (_norm(el.get(k)) for k in keys) if t]
    for phrase in words.ignore:  # harmless phrases such as "apply filters": taken out before matching
        texts = [t.replace(_norm(phrase), " ") if _contains(t, _norm(phrase)) else t for t in texts]
    texts = [t for t in (" ".join(t.split()) for t in texts) if t]
    per_site = _site_words(words, site)
    ignored = {w for s in per_site for w in s.ignore}
    button = is_button(el)
    if not button:
        href = str(el.get("href") or "")
        if not href:
            return Classification("normal")
        bad = _money_path(href, words)
        if bad:
            return Classification("money", f"link address {bad}")
        texts = [t for t in texts if len(t.split()) <= 5]  # link labels, not headlines
    for name, base in (("money", words.money), ("irreversible", words.irreversible), ("send", words.send)):
        if not button and name != "money":
            continue
        candidates = list(base) + [w for s in per_site for w in getattr(s, name)]
        # Longest phrase first, so the reported word is the specific one ("buy now", not "buy").
        for phrase in sorted(dict.fromkeys(candidates), key=lambda p: -len(p)):
            if phrase in ignored:
                continue
            if any(_contains(t, _norm(phrase)) for t in texts):
                return Classification(name, phrase)  # type: ignore[arg-type]
    return Classification("normal")


def _money_path(href: str, words: ActionWords) -> str | None:
    """The /checkout-style segment in a link's address, if any."""
    segments = [s.strip().strip("/").casefold() for s in words.money_link_paths if s.strip().strip("/")]
    if not segments:
        return None
    try:
        path = urlsplit(href).path.casefold()
    except ValueError:
        return None
    match = re.search(r"(?:^|/)(" + "|".join(re.escape(s) for s in segments) + r")(?=[/_-]|$)", path)
    return f"/{match.group(1)}" if match else None


def label_of(el: dict[str, Any]) -> str:
    """Short human label for an element: its text, else label/value/placeholder/name."""
    # An input's name never comes from its own value (that could leak a visible password): only a real
    # button-type input (submit/button/reset/image) is named by its value, because there the value IS the caption.
    caption_value = not _is_field(str(el.get("tag", "")).casefold(), str(el.get("type", "")).casefold())
    for key in ("text", "label", "value", "placeholder", "name"):
        if key == "value" and not caption_value:
            continue
        value = " ".join(str(el.get(key, "") or "").split())
        if value and not (key == "name" and looks_generated(value)):
            return value[:60]
    # icon-only controls: never just the tag ("a"): say what it is and where it goes
    href = str(el.get("href") or "")
    if href:
        parts = urlsplit(href)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        return f"link to {(parts.hostname or '?')}{path[:30]}"
    tag = str(el.get("tag", "element"))
    role = str(el.get("role", "")).casefold()
    if tag == "button" or role == "button":
        return "icon button (no name)"
    if tag in ("a", "input", "textarea"):
        return {"a": "link", "input": f"{el.get('type') or 'text'} field", "textarea": "text field"}[tag]
    # never the bare tag name ('div', 'span'): the role, else just "element"
    return f"{role} (no name)" if role else "element (no name)"
