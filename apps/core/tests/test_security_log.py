"""The security log line format (D102, Slice 58).

No database row is written: one logger, one format, and a refusal for any field
whose name looks like personal data. Slice 63 attaches the collector.
"""

from __future__ import annotations

import logging

import pytest

from apps.core import security_log
from apps.core.security_log import SECURITY_LOGGER, SecurityLogError, log_security_event

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _capture_security_lines(caplog):
    """Keep every security line of the test in ``caplog``."""
    caplog.set_level(logging.INFO, logger=SECURITY_LOGGER)
    return caplog


def test_the_line_names_the_event_and_the_user(caplog) -> None:
    line = log_security_event("password_changed", user=42)

    assert line == "event=password_changed user=42"
    assert "event=password_changed user=42" in caplog.text


def test_a_missing_user_prints_a_dash() -> None:
    assert log_security_event("otp_phone_cap", count=8) == "event=otp_phone_cap user=- count=8"


def test_extra_fields_follow_the_user(caplog) -> None:
    log_security_event("verify_locked", user=7, count=10, minutes=30)

    assert "count=10" in caplog.text
    assert "minutes=30" in caplog.text


def test_the_one_logger_is_badshah_security(caplog) -> None:
    log_security_event("step_up_passed", user=1)

    records = [record for record in caplog.records if record.name == SECURITY_LOGGER]
    assert len(records) == 1
    assert records[0].getMessage().startswith("event=step_up_passed")


def test_a_phone_field_is_refused_in_the_test_run() -> None:
    with pytest.raises(SecurityLogError):
        log_security_event("otp_phone_cap", phone="+919876543210")


def test_an_email_field_is_refused() -> None:
    with pytest.raises(SecurityLogError):
        log_security_event("email_changed", email="asha@example.com")


def test_an_address_field_is_refused() -> None:
    with pytest.raises(SecurityLogError):
        log_security_event("address_changed", address="12, MG Road")


def test_a_code_field_is_refused() -> None:
    with pytest.raises(SecurityLogError):
        log_security_event("otp_checked", code="123456")


def test_a_token_field_is_refused() -> None:
    with pytest.raises(SecurityLogError):
        log_security_event("step_up_passed", token="abc")


def test_a_password_field_is_refused() -> None:
    with pytest.raises(SecurityLogError):
        log_security_event("password_changed", password="hunter2")


def test_a_bad_field_is_dropped_outside_the_test_run(monkeypatch, caplog) -> None:
    # In production the line must still be written: only the field is dropped.
    monkeypatch.setattr(security_log, "_in_test_run", lambda: False)

    line = log_security_event("otp_phone_cap", phone="+919876543210", count=8)

    assert line == "event=otp_phone_cap user=- count=8"
    assert "+919876543210" not in caplog.text


def test_an_invalid_event_name_raises() -> None:
    with pytest.raises(SecurityLogError):
        log_security_event("Password Changed", user=1)


def test_a_value_longer_than_the_limit_is_cut(monkeypatch) -> None:
    monkeypatch.setattr(security_log, "_in_test_run", lambda: True)

    line = log_security_event("event_with_a_long_value", note="x" * 100)

    assert len(line) < 100
    assert line.endswith("x" * security_log.MAX_VALUE_LENGTH)


def test_a_newline_cannot_forge_a_second_line() -> None:
    line = log_security_event("step_up_failed", note="one\ntwo")

    assert "\n" not in line
    assert "note=one two" in line


def test_numbers_and_booleans_print_as_text() -> None:
    line = log_security_event("pause_changed", paused=True, ceiling=300)

    assert "paused=True" in line
    assert "ceiling=300" in line
