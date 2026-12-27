"""Remove OTP codes, card numbers and payment references from text before it is logged or shown to the brain.

Why: OTPs and card numbers are the most common secrets the agent will read (text messages, chats,
emails). Redacting them in code means they can't leak through a log, the database or a prompt.
Bias: when unsure, redact. A hidden harmless number costs little; a leaked OTP costs a lot.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any

CARD_TOKEN = "[REDACTED-CARD]"
OTP_TOKEN = "[REDACTED-OTP]"
REF_TOKEN = "[REDACTED-REF]"
ALL_KINDS: tuple[str, ...] = ("otp_codes", "card_numbers", "payment_refs")

# 13-19 digits, optionally split by spaces or dashes (e.g. "4111 1111 1111 1111").
# No Luhn check on purpose: any long digit run is redacted (fail safe).
# (?<!\w): a number glued to a letter ("w331234", "e12") is an id, not a secret.
_CARD = re.compile(r"(?<!\w)(?:\d[ -]?){12,18}\d(?!\d)")
# A 4-8 digit code, or a split code like "123 456" / "123-456".
_OTP_CANDIDATE = re.compile(r"(?<!\w)(?:\d{4,8}|\d{3}[ -]\d{3})(?!\d)")
# Words that make a nearby number look like a one-time code.
_OTP_CONTEXT = re.compile(
    r"otp|one[ -]?time|pass ?code|verification|verify|\bcode\b|\bpin\b|password",
    re.IGNORECASE,
)
_WINDOW = 40  # characters on each side of the number to look for a context word

# Payment references: the value after a label like "UTR", "RRN", "UPI Ref No",
# "Transaction ID", "Txn ID", "Reference No". The label stays so the text still reads sensibly.
_REF_KEYED = re.compile(
    r"\b(UTR|RRN|UPI\s*Ref(?:erence)?|Transaction\s*(?:ID|No|Number|Ref(?:erence)?)|"
    r"Txn\s*(?:ID|No|Ref)|Ref(?:erence)?\s*(?:No|Number|ID))"
    r"(\.?\s*(?:No\.?|Number|ID)?\s*[:#\-]?\s*)"
    r"([A-Za-z0-9][A-Za-z0-9\-]{5,})",
    re.IGNORECASE,
)
# A bare 12-digit number (UPI RRN/UTR, also Aadhaar "1234 5678 9012"): redacted even without a label.
_TWELVE = re.compile(r"(?<!\w)\d{4}[ -]?\d{4}[ -]?\d{4}(?!\d)")
# 91 (with or without +) and an Indian mobile number (starts 6-9) is a phone number, not a reference.
_IN_PHONE = re.compile(r"^\+?91[6-9]\d{9}$")


def _redact_refs(text: str) -> str:
    def keyed(match: re.Match[str]) -> str:
        value = match.group(3)
        if not any(c.isdigit() for c in value):
            return match.group(0)  # "Transaction ID: pending" is not a reference
        return match.group(1) + match.group(2) + REF_TOKEN

    def bare(match: re.Match[str]) -> str:
        return match.group(0) if _IN_PHONE.match(match.group(0)) else REF_TOKEN

    return _TWELVE.sub(bare, _REF_KEYED.sub(keyed, text))


def _redact_otp(text: str, context: str) -> str:
    def repl(match: re.Match[str]) -> str:
        nearby = text[max(0, match.start() - _WINDOW) : match.end() + _WINDOW]
        if _OTP_CONTEXT.search(nearby) or _OTP_CONTEXT.search(context):
            return OTP_TOKEN
        return match.group(0)

    return _OTP_CANDIDATE.sub(repl, text)


def redact(text: Any, kinds: Iterable[str] = ALL_KINDS, context: str = "") -> str:
    """Return text with secrets replaced. `context` (e.g. a dict key like "otp") counts as nearby words."""
    out = text if isinstance(text, str) else str(text)
    kinds = set(kinds)
    if "card_numbers" in kinds:  # cards first: they are longer than OTPs
        out = _CARD.sub(CARD_TOKEN, out)
    if "payment_refs" in kinds:  # before OTPs, so "Ref No 123456" is reported as a reference
        out = _redact_refs(out)
    if "otp_codes" in kinds:
        out = _redact_otp(out, context)
    return out


def redact_value(value: Any, kinds: Iterable[str] = ALL_KINDS, context: str = "") -> Any:
    """Redact strings inside dicts/lists (e.g. tool args). Dict keys count as context."""
    kinds = tuple(kinds)
    if isinstance(value, str):
        return redact(value, kinds, context)
    if isinstance(value, dict):
        return {k: redact_value(v, kinds, context=str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact_value(v, kinds, context) for v in value]
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        as_text = str(value)
        cleaned = redact(as_text, kinds, context)
        return cleaned if cleaned != as_text else value
    return value
