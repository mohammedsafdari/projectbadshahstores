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


# A run of six digits is an OTP, a PIN or a phone fragment, never a reason.
_DIGIT_RUN = re.compile(r"\d{6,}")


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


def clean_detail(detail: object) -> str:
    """A short, single-line reason, or an empty string when it looks personal.

    Slot 9's rule is that no personal data is stored. A detail is a word such
    as ``idle`` or ``VIEW_ORDERS``, so a long digit run (a code or a phone) or
    an ``@`` (an email address) means the caller made a mistake. In the test run
    that raises, so the suite catches it; in production the detail is dropped
    and the event is still stored.
    """
    text = str(detail or "").replace("\n", " ").replace("\r", " ")[:MAX_VALUE_LENGTH]
    if _DIGIT_RUN.search(text) or "@" in text:
        if _in_test_run():
            raise SecurityLogError("A security event detail must not hold personal data.")
        return ""
    return text


def record_security_event(
    event: str,
    *,
    user: object = None,
    detail: object = "",
    **fields: object,
) -> str | None:
    """Store one durable ``SecurityEvent`` row and still write the log line.

    Staff sign-ins, refusals and changes call this instead of
    ``log_security_event``: the log line is written first (so the same field
    rules apply), then the row that survives a log rotation. ``user`` may be a
    ``User`` instance or its id; the row keeps the id only.
    """
    # Imported here: settings modules and Django's own checks import this file
    # before the app registry is ready, and the model needs the registry.
    from apps.core.models import SecurityEvent

    user_pk = getattr(user, "pk", user)
    user_id = user_pk if isinstance(user_pk, int) else None
    line = log_security_event(event, user=user_id if user_id is not None else "-", **fields)
    if line is None:
        # The event name was refused: no row is stored for a line that was
        # not written, so both halves never disagree.
        return None
    SecurityEvent.objects.create(
        event=event,
        user_id=user_id,
        detail=clean_detail(detail),
    )
    return line
