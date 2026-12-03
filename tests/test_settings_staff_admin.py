"""Production refuses a guessable admin door and a switched-off second factor.

These tests import ``badshahstore.settings.prod`` fresh, with the same helpers
and cleanup fixtures ``tests/test_settings.py`` uses, so a value in the
machine's environment can never change a result. D103.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured

from tests.test_settings import (  # noqa: F401
    _clear_settings_modules,
    _import_prod_after_env,
    _revert_dot_env_changes,
)

# A valid door: sixteen characters, a trailing slash, and nothing a scanner
# tries first.
GOOD_PATH = "staff-door-example-1234/"


def _prod(monkeypatch: pytest.MonkeyPatch, **overrides: str | None) -> Any:
    return _import_prod_after_env(
        monkeypatch,
        DEBUG="0",
        SECRET_KEY="a-real-looking-secret-key",
        ALLOWED_HOSTS="example.com",
        **overrides,
    )


# ---------------------------------------------------------------------------
# The admin path
# ---------------------------------------------------------------------------
def test_prod_refuses_the_default_admin_path(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ImproperlyConfigured):
        _prod(monkeypatch, ADMIN_URL_PATH="admin/")


def test_prod_refuses_a_missing_admin_path(monkeypatch: pytest.MonkeyPatch) -> None:
    # No value at all falls back to base.py's "admin/", which is refused.
    with pytest.raises(ImproperlyConfigured):
        _prod(monkeypatch, ADMIN_URL_PATH=None)


def test_prod_refuses_a_fifteen_character_path(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ImproperlyConfigured):
        _prod(monkeypatch, ADMIN_URL_PATH="fifteen-chars-1/")


def test_prod_refuses_a_path_without_the_trailing_slash(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ImproperlyConfigured):
        _prod(monkeypatch, ADMIN_URL_PATH="staff-door-example-1234")


def test_prod_refuses_a_path_with_a_space(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ImproperlyConfigured):
        _prod(monkeypatch, ADMIN_URL_PATH="staff door example 12/")


def test_prod_refuses_a_path_with_a_slash_inside(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ImproperlyConfigured):
        _prod(monkeypatch, ADMIN_URL_PATH="staff/door/example-12/")


def test_prod_accepts_a_random_path(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _prod(monkeypatch, ADMIN_URL_PATH=GOOD_PATH)

    assert settings.ADMIN_URL_PATH == GOOD_PATH


def test_prod_accepts_hyphens_and_underscores(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _prod(monkeypatch, ADMIN_URL_PATH="a_b-c_d-e_f-g_h-1/")

    assert settings.ADMIN_URL_PATH == "a_b-c_d-e_f-g_h-1/"


def test_the_refusal_names_the_variable(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ImproperlyConfigured) as caught:
        _prod(monkeypatch, ADMIN_URL_PATH="admin/")

    assert "ADMIN_URL_PATH" in str(caught.value)


def test_the_refusal_does_not_print_the_value(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ImproperlyConfigured) as caught:
        _prod(monkeypatch, ADMIN_URL_PATH="too-short-path/")

    assert "too-short-path" not in str(caught.value)


# ---------------------------------------------------------------------------
# The second factor
# ---------------------------------------------------------------------------
def test_prod_refuses_the_second_factor_switched_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(ImproperlyConfigured):
        _prod(monkeypatch, ADMIN_URL_PATH=GOOD_PATH, STAFF_TWO_FACTOR_REQUIRED="0")


def test_prod_refuses_a_false_second_factor(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ImproperlyConfigured):
        _prod(monkeypatch, ADMIN_URL_PATH=GOOD_PATH, STAFF_TWO_FACTOR_REQUIRED="False")


def test_prod_defaults_the_second_factor_on(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _prod(monkeypatch, ADMIN_URL_PATH=GOOD_PATH)

    assert settings.STAFF_TWO_FACTOR_REQUIRED is True


def test_prod_keeps_the_second_factor_on(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _prod(monkeypatch, ADMIN_URL_PATH=GOOD_PATH, STAFF_TWO_FACTOR_REQUIRED="1")

    assert settings.STAFF_TWO_FACTOR_REQUIRED is True


# ---------------------------------------------------------------------------
# The other staff settings
# ---------------------------------------------------------------------------
def test_prod_keeps_the_thirty_minute_idle_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _prod(monkeypatch, ADMIN_URL_PATH=GOOD_PATH)

    assert settings.STAFF_SESSION_IDLE_SECONDS == 30 * 60


def test_prod_keeps_the_twelve_hour_absolute_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _prod(monkeypatch, ADMIN_URL_PATH=GOOD_PATH)

    assert settings.STAFF_SESSION_ABSOLUTE_SECONDS == 12 * 60 * 60


def test_prod_names_the_issuer_in_the_app(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _prod(monkeypatch, ADMIN_URL_PATH=GOOD_PATH)

    assert settings.OTP_TOTP_ISSUER == "Badshah Store"


def test_prod_installs_the_otp_middleware(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _prod(monkeypatch, ADMIN_URL_PATH=GOOD_PATH)

    assert "django_otp.middleware.OTPMiddleware" in settings.MIDDLEWARE
    assert "apps.accounts.staff_gate.StaffTwoFactorMiddleware" in settings.MIDDLEWARE
    assert "apps.accounts.staff_session.StaffSessionLifetimeMiddleware" in settings.MIDDLEWARE


def test_prod_installs_the_project_admin_site(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _prod(monkeypatch, ADMIN_URL_PATH=GOOD_PATH)

    assert "badshahstore.apps.BadshahAdminConfig" in settings.INSTALLED_APPS


def test_prod_keeps_both_otp_plugins(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = _prod(monkeypatch, ADMIN_URL_PATH=GOOD_PATH)

    assert "django_otp.plugins.otp_totp" in settings.INSTALLED_APPS
    assert "django_otp.plugins.otp_static" in settings.INSTALLED_APPS
