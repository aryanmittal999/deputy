"""OTP codes and card numbers never survive redaction; ordinary numbers do."""

from __future__ import annotations

import pytest

from agent.core.redact import CARD_TOKEN, OTP_TOKEN, redact, redact_value


@pytest.mark.parametrize(
    "text, secret",
    [
        ("Your OTP is 482913. Do not share it.", "482913"),
        ("482913 is your verification code for Example Shop", "482913"),
        ("Use code 123 456 to sign in", "123 456"),
        ("Your one-time password: 7731", "7731"),
        ("PIN 90210 for your parcel", "90210"),
    ],
)
def test_otp_codes_are_redacted(text: str, secret: str) -> None:
    out = redact(text)
    assert secret not in out
    assert OTP_TOKEN in out


@pytest.mark.parametrize(
    "text, secret",
    [
        ("Card 4111 1111 1111 1111 was charged", "4111 1111 1111 1111"),
        ("card no 4111-1111-1111-1111", "4111-1111-1111-1111"),
        ("ending 5500000000000004 thanks", "5500000000000004"),
    ],
)
def test_card_numbers_are_redacted(text: str, secret: str) -> None:
    out = redact(text)
    assert secret not in out
    assert CARD_TOKEN in out


@pytest.mark.parametrize(
    "text",
    [
        "A Long Series S5 E4 from 20:00",
        "The party on 2026-12-05 at 7 pm",
        "Call me at 9876543210",
        "Free again in 3h 20m",
    ],
)
def test_ordinary_text_is_untouched(text: str) -> None:
    assert redact(text) == text


def test_redaction_is_idempotent() -> None:
    once = redact("OTP 482913, card 4111 1111 1111 1111")
    assert redact(once) == once


def test_dict_key_counts_as_context() -> None:
    out = redact_value({"otp": "482913", "song": "Track 2024", "nested": [{"code": 5512}]})
    assert out["otp"] == OTP_TOKEN
    assert out["song"] == "Track 2024"
    assert out["nested"][0]["code"] == OTP_TOKEN


def test_kinds_select_what_is_redacted() -> None:
    out = redact("OTP 482913 card 4111111111111111", kinds=["card_numbers"])
    assert "482913" in out and CARD_TOKEN in out


def test_window_and_element_ids_are_not_secrets() -> None:
    """An app name ending in "Code" on one line once hid the next line's window id."""
    text = "w526194 | Visual Studio Code | Code.exe\n  w331234 | Chrome | chrome.exe\ne4821 Button \"code\""
    assert redact(text) == text


def test_otp_after_punctuation_is_still_redacted() -> None:
    assert "482913" not in redact("Your code:482913")
    assert "482913" not in redact("OTP-482913")
