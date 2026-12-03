"""One line per security event, ready for Slice 63 to collect (D102, Slice 58).

Nothing is written to the database here: this is the one place that decides what
a security line looks like, so a later slice can point a collector at the logger
``badshah.security`` and change no caller.

The line format is ``event=<name> user=<id or ->`` followed by short
``key=value`` fields. Personal data never goes in: a field whose *name* looks
like a phone number, an email address, an address, a code, a token or a
password is refused. In the test run that refusal raises, so a careless call
fails the suite; in production it drops the field and keeps the line.
"""

from __future__ import annotations

import logging
import re
import sys

# The one logger every security event uses (D102). A collector in Slice 63
# attaches to this name and needs no change in the code that logs.
SECURITY_LOGGER = "badshah.security"

logger = logging.getLogger(SECURITY_LOGGER)

# An event name is lowercase letters, digits and underscores, at most 48 long.
_EVENT_NAME = re.compile(r"^[a-z][a-z0-9_]{0,47}$")

# A field whose name contains one of these words carries personal data or a
# secret, so it is never printed. The check is on the *name*, because that is
# all this function can see before the value would be written.
FORBIDDEN_FIELD_PARTS = (
    "phone",
    "mobile",
    "email",
    "address",
    "code",
    "token",
    "password",
    "otp",
    "secret",
    "pin",
)

# A field value longer than this is cut: a long string is where a phone number
# or a message text would hide.
MAX_VALUE_LENGTH = 40


class SecurityLogError(ValueError):
    """A security event was built in a way that could leak personal data."""


def _in_test_run() -> bool:
    """True inside pytest, where a bad field must fail instead of being dropped.

    ``sys.modules`` holds every module Python has imported; pytest puts itself
    there before it imports the project, so its presence is a reliable "this is
    a test run" test without adding a setting for it.
    """
    return "pytest" in sys.modules


def _is_forbidden(name: str) -> bool:
    """True when a field name contains a word that marks personal data."""
    lowered = name.lower()
    # ``any(...)`` stops at the first match, so this is one short loop.
    return any(part in lowered for part in FORBIDDEN_FIELD_PARTS)


def log_security_event(event: str, **fields: object) -> str | None:
    """Write one security line and return it, or None when it was refused.

    ``**fields`` collects the keyword arguments into a dict, which is what lets
    the caller pass any short detail (``reason``, ``count``) without this
    function naming each one. ``user`` is the one field with a fixed place; a
    missing user prints ``-``.
    """
    if not _EVENT_NAME.match(event):
        if _in_test_run():
            raise SecurityLogError("A security event name must be lowercase letters and digits.")
        logger.warning("Security event dropped: the event name is not valid")
        return None

    user = fields.pop("user", "-")
    # A user id is an integer, never a phone number or an email address.
    user_text = str(user) if user not in (None, "") else "-"

    parts = [f"event={event}", f"user={user_text}"]
    for name, value in fields.items():
        if _is_forbidden(name):
            if _in_test_run():
                raise SecurityLogError(
                    f"Security field {name!r} looks like personal data or a secret."
                )
            # Production: keep the line, drop the field, and say so without
            # printing the value or the name (the name itself may be the data).
            logger.warning("Security event field dropped: event=%s", event)
            continue
        text = str(value)[:MAX_VALUE_LENGTH]
        # Replace any newline so one event can never forge a second line.
        text = text.replace("\n", " ").replace("\r", " ")
        parts.append(f"{name}={text}")

    line = " ".join(parts)
    logger.info(line)
    return line
