"""The shop's own password rule (D102, Slice 58).

Django's four validators already refuse a short, common or all-digit password
and one that looks like the account's own name. This one adds the three facts
that identify a customer to this shop: the digits of the phone number, the part
of the email before the ``@``, and the shop's own name.

Only a new password is checked: an existing short password still logs in, and
no stored hash is touched.
"""

from __future__ import annotations

from django.core.exceptions import ValidationError
from django.db import DatabaseError

from apps.accounts.auth_presentation import (
    PASSWORD_CONTAINS_EMAIL_MESSAGE,
    PASSWORD_CONTAINS_PHONE_MESSAGE,
    PASSWORD_CONTAINS_SHOP_NAME_MESSAGE,
    PASSWORD_HELP_TEXT,
    PASSWORD_TOO_SHORT_FOR_STAFF_MESSAGE,
)
from apps.accounts.models import User
from apps.core.services import get_shop_settings

# The shortest value that is worth refusing: a two-letter piece of an email
# address appears in far too many ordinary passwords.
MIN_FRAGMENT_LENGTH = 3

# A staff password is longer than a customer's (D103, decision 8): it opens the
# screens that move money, so twelve characters, not the customer's ten.
STAFF_MIN_LENGTH = 12
# A phone number's last ten digits are the part a customer would type.
PHONE_DIGITS = 10


def _phone_fragments(phone: str) -> list[str]:
    """The digit strings a password must not contain for this phone."""
    digits = "".join(character for character in phone if character.isdigit())
    fragments = []
    if len(digits) >= PHONE_DIGITS:
        fragments.append(digits[-PHONE_DIGITS:])
    if len(digits) >= 8:
        fragments.append(digits)
    return fragments


def _email_fragments(email: str | None) -> list[str]:
    """The part before the ``@``, lowered, with and without its dots.

    A customer writes "asha.sharma" in the address but "ashasharma" in a
    password, so both spellings are refused.
    """
    if not email:
        return []
    local = email.split("@", 1)[0].strip().lower()
    fragments = [local, local.replace(".", "")]
    return [item for item in fragments if len(item) >= MIN_FRAGMENT_LENGTH]


def _shop_fragments() -> list[str]:
    """The shop's own name, lowered, with and without its spaces.

    A form check may run where there is no database (a plain unit test of the
    form), and a password rule must not fail there. Only this one fragment is
    skipped; the phone and email rules always run.
    """
    try:
        name = (get_shop_settings().shop_name or "").strip().lower()
    except (DatabaseError, RuntimeError):
        return []
    if len(name) < MIN_FRAGMENT_LENGTH:
        return []
    return [name, name.replace(" ", "")]


class ShopAttributePasswordValidator:
    """Refuse a password built from this customer's phone, email or shop name.

    Django builds every entry of ``AUTH_PASSWORD_VALIDATORS`` by calling its
    class with the entry's ``OPTIONS`` as keyword arguments, so ``__init__``
    must accept them and do nothing with them.
    """

    def __init__(self, **options: object) -> None:
        self.options = options

    def validate(self, password: str, user: User | None = None) -> None:
        """Raise ``ValidationError`` when the password contains a known fact."""
        if user is None:
            # No account to compare with (for example a reset page for an
            # unknown phone): there is nothing to refuse here.
            return
        # ``getattr`` because a form may be checked against a plain object in a
        # unit test; only a real staff account gets the longer rule.
        if getattr(user, "is_staff", False) and len(password) < STAFF_MIN_LENGTH:
            raise ValidationError(
                PASSWORD_TOO_SHORT_FOR_STAFF_MESSAGE,
                code="password_too_short_staff",
            )
        lowered = password.lower()
        for fragment in _phone_fragments(user.phone or ""):
            if fragment in password:
                raise ValidationError(
                    PASSWORD_CONTAINS_PHONE_MESSAGE,
                    code="password_contains_phone",
                )
        if any(fragment in lowered for fragment in _email_fragments(user.email)):
            raise ValidationError(
                PASSWORD_CONTAINS_EMAIL_MESSAGE,
                code="password_contains_email",
            )
        if any(fragment in lowered for fragment in _shop_fragments()):
            raise ValidationError(
                PASSWORD_CONTAINS_SHOP_NAME_MESSAGE,
                code="password_contains_shop",
            )

    def get_help_text(self) -> str:
        """The one sentence the password field shows under its label."""
        return str(PASSWORD_HELP_TEXT)
