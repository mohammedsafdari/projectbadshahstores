"""
Badshah Store — test settings.

Uses PostgreSQL from the environment (same DATABASE_URL pattern as dev).
Do not fall back to SQLite; our locking/constraint tests need Postgres.

pytest-django adds the test_ prefix to the database name automatically, so
this module does not override the database name here.
"""

from django.conf.global_settings import SESSION_COOKIE_NAME

from badshahstore.settings.base import *  # noqa: F403

DEBUG = False

SECRET_KEY = env(
    "SECRET_KEY",
    default="test-only-insecure-secret-key",
)

# Locmem cache is fine for tests and keeps Redis out of the test runner.
CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "badshahstore-test",
    }
}

# The test run keeps one session cookie so that force_login works on every
# page; the tests in tests/test_staff_session_split.py turn the split on with
# override_settings.
STAFF_SESSION_COOKIE_NAME = SESSION_COOKIE_NAME

# The staff second factor is off for the whole suite, because thousands of
# existing tests sign a staff member in with force_login. The tests that prove
# the second factor turn it on with override_settings (D103, decision 10).
STAFF_TWO_FACTOR_REQUIRED = False

# The admin stays at its friendly path in the tests; the production refusal is
# tested by reading the production settings file, and the probe by overriding
# this value in one test (D103).
ADMIN_URL_PATH = "admin/"

# The fake gateway is allowed in tests, so no test ever touches the network.
# Each test still chooses its provider through override_settings.
PAYMENT_ALLOW_FAKE_GATEWAY = True

CELERY_TASK_ALWAYS_EAGER = True
CELERY_TASK_EAGER_PROPAGATES = True
CELERY_TASK_STORE_EAGER_RESULT = False
CELERY_TASK_IGNORE_RESULT = True

# Fast password hashing for tests.
PASSWORD_HASHERS = [
    "django.contrib.auth.hashers.MD5PasswordHasher",
]
