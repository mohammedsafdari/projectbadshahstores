"""The bulk-read alarm (D104): sixty customer records an hour, then one event.

The counter lives in the cache and never blocks anything. One event per account
per hour is the whole point, so a busy hour cannot fill the owner's list.
"""

from __future__ import annotations

import pytest
from django.core.cache import cache

from apps.accounts.models import User
from apps.core.bulk_read import CUSTOMER_READ_LIMIT, note_customer_read
from apps.core.models import SecurityEvent
from tests.factories import UserFactory

pytestmark = pytest.mark.django_db


def _staff(role: str = User.ROLE_MANAGER) -> User:
    return UserFactory(is_staff=True, role=role)


@pytest.fixture(autouse=True)
def _empty_cache():
    """Every test starts with empty counters, so one test cannot warm another."""
    cache.clear()
    yield
    cache.clear()


def test_the_limit_is_sixty_records_an_hour() -> None:
    assert CUSTOMER_READ_LIMIT == 60


def test_the_counter_returns_the_running_total() -> None:
    staff = _staff()

    assert note_customer_read(staff, 10) == 10
    assert note_customer_read(staff, 5) == 15


def test_sixty_records_write_no_event() -> None:
    note_customer_read(_staff(), 60)

    assert SecurityEvent.objects.filter(event="staff_bulk_read").count() == 0


def test_sixty_one_records_write_one_event() -> None:
    note_customer_read(_staff(), 61)

    assert SecurityEvent.objects.filter(event="staff_bulk_read").count() == 1


def test_a_second_call_in_the_same_hour_writes_no_second_event() -> None:
    staff = _staff()
    note_customer_read(staff, 61)

    note_customer_read(staff, 10)

    assert SecurityEvent.objects.filter(event="staff_bulk_read").count() == 1


def test_two_accounts_are_counted_separately() -> None:
    first = _staff()
    second = _staff()

    note_customer_read(first, 61)
    note_customer_read(second, 10)

    assert SecurityEvent.objects.filter(event="staff_bulk_read", user=first).count() == 1
    assert SecurityEvent.objects.filter(event="staff_bulk_read", user=second).count() == 0


def test_a_customer_counts_nothing() -> None:
    assert note_customer_read(UserFactory(), 100) == 0
    assert SecurityEvent.objects.count() == 0


def test_anonymous_counts_nothing() -> None:
    assert note_customer_read(None, 100) == 0
    assert SecurityEvent.objects.count() == 0


def test_a_zero_count_changes_nothing() -> None:
    assert note_customer_read(_staff(), 0) == 0
    assert SecurityEvent.objects.count() == 0


def test_an_inactive_staff_account_counts_nothing() -> None:
    staff = UserFactory(is_staff=True, role=User.ROLE_MANAGER, is_active=False)

    assert note_customer_read(staff, 100) == 0
