"""The shop's password rule (D102, Slice 58).

Ten characters at least, and no phone digits, no email name and no shop name.
Only a new password is checked: an existing shorter one still signs in.
"""

from __future__ import annotations

import pytest
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.test import Client
from django.urls import reverse

from apps.accounts.auth_presentation import (
    PASSWORD_CONTAINS_EMAIL_MESSAGE,
    PASSWORD_CONTAINS_PHONE_MESSAGE,
    PASSWORD_CONTAINS_SHOP_NAME_MESSAGE,
)
from apps.accounts.forms import ChangePasswordForm, ResetPasswordForm, SignupForm
from apps.accounts.models import User
from apps.accounts.password_rules import ShopAttributePasswordValidator
from apps.orders.tests.checkout_helpers import clear_settings, reset_settings, set_settings

pytestmark = pytest.mark.django_db

PHONE = "+919876543210"
EMAIL = "asha.sharma@example.com"
SHOP_NAME = "Badshah Stores"


@pytest.fixture(autouse=True)
def _settings_row():
    reset_settings()
    set_settings(shop_name=SHOP_NAME)
    yield
    cache.clear()
    clear_settings()


def _customer(email: str = EMAIL) -> User:
    return User.objects.create_user(phone=PHONE, email=email)


def _validate(password: str, user: User | None = None) -> None:
    """Run Django's whole validator chain, as every new password does."""
    validate_password(password, user=user)


def test_nine_characters_are_refused() -> None:
    with pytest.raises(ValidationError):
        _validate("Ab1!efghi")


def test_ten_characters_with_the_other_rules_satisfied_are_accepted() -> None:
    _validate("Kabuli-chana-42", user=_customer())


def test_the_phone_digits_are_refused() -> None:
    with pytest.raises(ValidationError) as raised:
        _validate("Ab1!9876543210", user=_customer())

    assert str(PASSWORD_CONTAINS_PHONE_MESSAGE) in str(raised.value)


def test_the_full_international_digits_are_refused() -> None:
    with pytest.raises(ValidationError):
        _validate("Ab1!919876543210", user=_customer())


def test_the_email_name_is_refused() -> None:
    with pytest.raises(ValidationError) as raised:
        _validate("Ab1!ashasharma", user=_customer())

    assert str(PASSWORD_CONTAINS_EMAIL_MESSAGE) in str(raised.value)


def test_the_shop_name_is_refused_in_any_letter_case() -> None:
    with pytest.raises(ValidationError) as raised:
        _validate("Ab1!badshahstores", user=_customer())

    assert str(PASSWORD_CONTAINS_SHOP_NAME_MESSAGE) in str(raised.value)


def test_a_shop_name_is_only_refused_when_the_owner_has_set_one() -> None:
    set_settings(shop_name="")

    _validate("Ab1!badshahstores", user=_customer())


def test_an_unknown_account_skips_the_shop_rule() -> None:
    # The reset page for an unknown phone has no account to compare against.
    ShopAttributePasswordValidator().validate("kabuli-chana-42", user=None)


def test_the_validator_has_help_text() -> None:
    assert "10" in ShopAttributePasswordValidator().get_help_text()


def test_the_phone_rule_ignores_a_number_that_is_not_the_accounts() -> None:
    _validate("Ab1!9123456780", user=_customer())


def test_a_signup_uses_the_rule() -> None:
    form = SignupForm(
        {
            "phone": PHONE,
            "full_name": "Asha Sharma",
            "email": "other@example.com",
            "password1": "Ab1!9876543210",
            "password2": "Ab1!9876543210",
        }
    )

    assert not form.is_valid()
    assert str(PASSWORD_CONTAINS_PHONE_MESSAGE) in str(form.errors["password1"])


def test_a_reset_uses_the_rule() -> None:
    form = ResetPasswordForm(
        {
            "code": "123456",
            "new_password1": "Ab1!ashasharma",
            "new_password2": "Ab1!ashasharma",
        },
        user=_customer(),
    )

    assert not form.is_valid()
    assert str(PASSWORD_CONTAINS_EMAIL_MESSAGE) in str(form.errors["new_password1"])


def test_a_password_change_uses_the_rule() -> None:
    user = _customer()
    form = ChangePasswordForm(
        {
            "current_password": "old-password-1",
            "new_password1": "Ab1!badshahstores",
            "new_password2": "Ab1!badshahstores",
        },
        user=user,
        require_current=True,
    )

    assert not form.is_valid()
    # ``as_data`` gives the message objects, not the HTML-escaped list.
    errors = form.errors.as_data()["new_password1"]
    assert [str(error.message) for error in errors] == [str(PASSWORD_CONTAINS_SHOP_NAME_MESSAGE)]


def test_an_existing_short_password_still_signs_in() -> None:
    user = _customer()
    user.set_password("short123")
    user.save(update_fields=["password", "updated_at"])

    response = Client().post(
        reverse("account_login"),
        {"method": "password", "identifier": PHONE, "password": "short123"},
    )

    assert response.status_code == 302
    assert response["Location"] == reverse("home")


def test_the_length_rule_is_ten_in_the_settings() -> None:
    from django.conf import settings

    entry = next(
        item
        for item in settings.AUTH_PASSWORD_VALIDATORS
        if item["NAME"].endswith("MinimumLengthValidator")
    )

    assert entry["OPTIONS"]["min_length"] == 10


def test_the_shop_validator_is_last_in_the_chain() -> None:
    from django.conf import settings

    names = [item["NAME"] for item in settings.AUTH_PASSWORD_VALIDATORS]

    assert names[-1] == "apps.accounts.password_rules.ShopAttributePasswordValidator"
