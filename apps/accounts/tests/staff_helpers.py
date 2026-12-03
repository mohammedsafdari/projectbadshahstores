"""Small helpers shared by the staff second-factor tests (D103, Slice 59).

Nothing here is a test: pytest collects only ``test_*.py``, so this module is
imported by the eight test files that need a staff account, an authenticator
device and the six digits it would accept right now.

The name is not ``test_*`` on purpose, and no helper talks to the network.
"""

from __future__ import annotations

import time

from django.test import Client
from django_otp.oath import TOTP
from django_otp.plugins.otp_totp.models import TOTPDevice

from apps.accounts.models import User
from apps.accounts.staff_session import (
    SESSION_STAFF_LAST_SEEN_AT,
    SESSION_STAFF_SIGNED_IN_AT,
)
from tests.factories import UserFactory

# A staff password long enough for the twelve-character rule (D103), free of
# the phone digits, the email address and the shop's name, and written in the
# same low-entropy style as the other test files: gitleaks' generic-api-key
# rule flags long word-like strings with enough variety as possible secrets.
PASSWORD = "kabuli-chana-42"
SHORT_PASSWORD = "short-one"

# The admin login's own phone. It is a test number, never a real one.
PHONE = "+919876500001"


def make_staff(*, phone: str | None = None, password: str = PASSWORD, **fields) -> User:
    """One saved staff account with a usable password.

    ``UserFactory`` already inserted the row; the password is set afterwards
    because the factory leaves the password unusable. ``fields`` lets a test
    choose the role, ``must_change_password`` or anything else on the model.
    """
    values: dict[str, object] = {"is_staff": True, "role": User.ROLE_OWNER}
    values.update(fields)
    if phone is not None:
        values["phone"] = phone
    user = UserFactory(**values)
    user.set_password(password)
    user.save(update_fields=["password", "updated_at"])
    return user


def confirmed_device(user: User) -> TOTPDevice:
    """A device that already proved itself, as an enrolled phone would be."""
    return TOTPDevice.objects.create(user=user, name="Phone", confirmed=True)


def pending_device(user: User) -> TOTPDevice:
    """A device nobody has proved yet, as the enrolment page creates one."""
    return TOTPDevice.objects.create(user=user, name="Phone", confirmed=False)


def current_token(device: TOTPDevice) -> str:
    """The six digits this device would accept right now.

    The library's ``TOTP`` object is the same one ``verify_token`` uses, so the
    test computes the code from the device's own key instead of guessing one.
    """
    totp = TOTP(device.bin_key, device.step, device.t0, device.digits, device.drift)
    totp.time = time.time()
    return f"{totp.token():0{device.digits}d}"


def verified_client(user: User, device: TOTPDevice | None = None) -> Client:
    """A signed-in client whose session already holds a confirmed device.

    This is what ``django_otp.login`` writes on a real request: the device's
    persistent id under ``otp_device_id``. ``force_login`` alone writes no such
    key, which is exactly why the gate sends that session to the 2FA page.
    """
    device = device or confirmed_device(user)
    client = Client()
    client.force_login(user)
    session = client.session
    session["otp_device_id"] = device.persistent_id
    session.save()
    return client


def stamp_staff_session(
    client: Client,
    *,
    signed_in_at: float | None = None,
    last_seen_at: float | None = None,
) -> None:
    """Write the two staff clocks into this client's session."""
    moment = time.time()
    session = client.session
    session[SESSION_STAFF_SIGNED_IN_AT] = moment if signed_in_at is None else signed_in_at
    session[SESSION_STAFF_LAST_SEEN_AT] = moment if last_seen_at is None else last_seen_at
    session.save()
