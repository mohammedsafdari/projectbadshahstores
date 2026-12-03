"""Where the staff door is, in one place (D103, Slice 59).

The admin path is no longer the word every scanner tries first: it comes from
the ``ADMIN_URL_PATH`` setting. Every module that has to tell a staff request
from a shop request asks this file instead of writing ``"/admin/"`` itself, so
one setting moves the whole door.

The ``/staff/`` prefix is not secret. It stays as it is, behind a sign-in and
the second factor.
"""

from __future__ import annotations

import re

from django.conf import settings

# The prefix of the project's own staff screens. It is public knowledge: the
# screens behind it are what is protected (D103, decision 6).
STAFF_PREFIX = "/staff/"

# What a production admin path must look like: sixteen or more letters, digits,
# hyphens and underscores. The trailing slash is added by ADMIN_URL_PATH.
ADMIN_SLUG_PATTERN = re.compile(r"^[A-Za-z0-9_-]{16,}$")

# The value a fresh install uses. It is refused by the production settings.
DEFAULT_ADMIN_SLUG = "admin"


def admin_slug() -> str:
    """The admin path without its slashes, read fresh from the settings.

    Reading ``settings`` on every call (instead of once at import) is what lets
    ``override_settings`` change the door in a test, and what lets one running
    process pick up the value the environment gave it.
    """
    raw = str(getattr(settings, "ADMIN_URL_PATH", "admin/") or "")
    # Spaces are trimmed first, then the slashes: a value pasted with a stray
    # space at either end would otherwise keep it (and fail the production rule).
    slug = raw.strip().strip("/")
    # An empty setting would build the prefix "//", which matches every path
    # that starts with a slash, so it falls back to the dev default.
    return slug or DEFAULT_ADMIN_SLUG


def admin_prefix() -> str:
    """The admin path with both slashes, ready for ``str.startswith``."""
    return f"/{admin_slug()}/"


def staff_prefixes() -> tuple[str, ...]:
    """The two prefixes that belong to the staff side of the site."""
    return (admin_prefix(), STAFF_PREFIX)


def is_admin_path(path: str) -> bool:
    """True for a request that belongs to the Django admin."""
    return path.startswith(admin_prefix())


def is_staff_path(path: str) -> bool:
    """True on the admin and staff paths, false everywhere else."""
    # str.startswith accepts a tuple of prefixes, so one call tests both.
    return path.startswith(staff_prefixes())


def admin_path_is_the_default() -> bool:
    """True while the admin still sits at the well-known ``/admin/``.

    Development and the tests use the default, so they must keep working at
    ``/admin/``. Production refuses to start with this value (D103).
    """
    return admin_slug() == DEFAULT_ADMIN_SLUG


def admin_probe_prefix() -> str:
    """The literal path a scanner tries, which only matters once it is wrong."""
    return f"/{DEFAULT_ADMIN_SLUG}/"
