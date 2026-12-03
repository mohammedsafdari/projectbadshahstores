"""Signing out the other sessions, and the counter behind it (D102, Slice 58).

Django stores a hash of the user in every session. ``User.session_epoch`` is
part of that hash (see ``User.get_session_auth_hash``), so bumping the counter
makes every other session's stored hash wrong; Django's own middleware then
flushes those sessions on their next request. The session that did the bump is
refreshed with ``update_session_auth_hash`` and stays signed in.
"""

from __future__ import annotations

from django.contrib.auth import update_session_auth_hash
from django.db.models import F
from django.http import HttpRequest

from apps.accounts.models import User
from apps.core.security_log import log_security_event

SECURITY_EVENT_SIGNED_OUT = "sign_out_everywhere"


def bump_session_epoch(user: User) -> int:
    """Add one to the user's session counter and return the new value.

    ``F("session_epoch") + 1`` does the addition in the database, so two
    requests at the same moment cannot both write the same number.
    """
    User.objects.filter(pk=user.pk).update(session_epoch=F("session_epoch") + 1)
    # The object in memory still holds the old value: read only that column.
    user.refresh_from_db(fields=["session_epoch"])
    return user.session_epoch


def sign_out_everywhere(request: HttpRequest, user: User) -> int:
    """Sign out every other session of this customer and keep this one.

    The caller must be signed in: the current session is re-hashed against the
    new counter, which is what keeps it alive while the others fall away.
    """
    epoch = bump_session_epoch(user)
    update_session_auth_hash(request, user)
    log_security_event(SECURITY_EVENT_SIGNED_OUT, user=user.pk, epoch=epoch)
    return epoch
