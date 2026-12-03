"""Shared fixtures for the accounts tests (D103, Slice 59).

The staff login counter is a cache key made from the account's primary key, and
the per-address limit is a key made from the address and the hour. Neither is a
database row, and the test database hands every test the same small ids again,
so without this clear one test's five wrong tries would lock the next test's
account. The cache is emptied before and after each test, which costs nothing.
"""

from __future__ import annotations

import pytest
from django.core.cache import cache


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    cache.clear()
    yield
    cache.clear()
