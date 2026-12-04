"""The gate on a stock write-off (D104).

An adjust or damage entry that removes stock is valued at the selling price.
At or above the shop's threshold it waits for a second person; receiving stock,
or an adjustment that adds some, never does.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from django.test import Client
from django.urls import reverse

from apps.accounts.models import User
from apps.catalog.models import ProductVariant
from apps.catalog.tests.factories import ProductVariantFactory
from apps.core.approvals import ApprovalRequired, approve_request
from apps.core.models import ApprovalRequest, ShopSettings
from apps.inventory.models import InventoryMovement
from apps.inventory.services import (
    adjust_stock,
    count_stock,
    get_on_hand,
    receive_stock,
    record_damage,
)
from apps.orders.tests.staff_helpers import staff

pytestmark = pytest.mark.django_db

# The factory's selling price is 95.00, so 30 units are worth 2,850 and 2 units
# are worth 190.
SELLING_PRICE = Decimal("95.00")


def _threshold(amount: str = "2000.00") -> None:
    row = ShopSettings.load()
    row.sensitive_action_threshold = Decimal(amount)
    row.save(update_fields=["sensitive_action_threshold", "updated_at"])


def _stocked(quantity: str = "50") -> ProductVariant:
    variant = ProductVariantFactory(selling_price=SELLING_PRICE)
    receive_stock(variant=variant, quantity=Decimal(quantity))
    return variant


def _movement_count() -> int:
    return InventoryMovement.objects.count()


def test_receiving_stock_is_never_gated() -> None:
    _threshold()
    variant = ProductVariantFactory(selling_price=SELLING_PRICE)
    before = _movement_count()

    receive_stock(variant=variant, quantity=Decimal("500"), created_by=staff(User.ROLE_MANAGER))

    assert _movement_count() == before + 1
    assert ApprovalRequest.objects.count() == 0


def test_an_adjustment_that_adds_stock_is_never_gated() -> None:
    _threshold()
    variant = _stocked("10")

    adjust_stock(
        variant=variant,
        quantity_change=Decimal("100"),
        reason="Found in the store room",
        created_by=staff(User.ROLE_MANAGER),
    )

    assert get_on_hand(variant) == Decimal("110.000")
    assert ApprovalRequest.objects.count() == 0


def test_a_small_write_off_runs_at_once() -> None:
    _threshold()
    variant = _stocked("10")

    adjust_stock(
        variant=variant,
        quantity_change=Decimal("-2"),
        reason="Torn packets",
        created_by=staff(User.ROLE_MANAGER),
    )

    assert get_on_hand(variant) == Decimal("8.000")
    assert ApprovalRequest.objects.get().state == ApprovalRequest.State.APPROVED


def test_a_write_off_above_the_threshold_is_queued_and_moves_nothing() -> None:
    _threshold()
    variant = _stocked("50")
    before = _movement_count()

    with pytest.raises(ApprovalRequired) as caught:
        adjust_stock(
            variant=variant,
            quantity_change=Decimal("-30"),
            reason="Damaged in the rain",
            created_by=staff(User.ROLE_MANAGER),
        )

    assert caught.value.request.amount == Decimal("2850.00")
    assert caught.value.request.kind == ApprovalRequest.Kind.STOCK_WRITEOFF
    assert caught.value.request.parameters["movement"] == "adjust"
    assert _movement_count() == before
    assert get_on_hand(variant) == Decimal("50.000")


def test_damage_at_the_threshold_is_queued() -> None:
    _threshold()
    variant = _stocked("50")
    before = _movement_count()

    with pytest.raises(ApprovalRequired) as caught:
        record_damage(
            variant=variant,
            quantity=Decimal("30"),
            reason="Leaking",
            created_by=staff(User.ROLE_MANAGER),
        )

    assert caught.value.request.parameters["movement"] == "damage"
    assert caught.value.request.amount == Decimal("2850.00")
    assert _movement_count() == before


def test_a_small_damage_entry_runs_at_once() -> None:
    _threshold()
    variant = _stocked("10")

    record_damage(
        variant=variant,
        quantity=Decimal("2"),
        reason="Torn pack",
        created_by=staff(User.ROLE_MANAGER),
    )

    assert get_on_hand(variant) == Decimal("8.000")


def test_a_count_that_finds_less_is_queued() -> None:
    _threshold()
    variant = _stocked("50")
    before = _movement_count()

    with pytest.raises(ApprovalRequired) as caught:
        count_stock(
            variant=variant,
            counted_quantity=Decimal("10"),
            reason="Monthly count",
            created_by=staff(User.ROLE_MANAGER),
        )

    # 40 missing units at 95.00 are 3,800.
    assert caught.value.request.amount == Decimal("3800.00")
    assert caught.value.request.parameters["movement"] == "count"
    assert _movement_count() == before


def test_a_count_that_finds_more_runs_at_once() -> None:
    _threshold()
    variant = _stocked("10")

    count_stock(
        variant=variant,
        counted_quantity=Decimal("30"),
        reason="Monthly count",
        created_by=staff(User.ROLE_MANAGER),
    )

    assert get_on_hand(variant) == Decimal("30.000")
    assert ApprovalRequest.objects.count() == 0


def test_a_count_that_matches_writes_nothing_and_queues_nothing() -> None:
    _threshold()
    variant = _stocked("10")

    movement = count_stock(
        variant=variant,
        counted_quantity=Decimal("10"),
        reason="Monthly count",
        created_by=staff(User.ROLE_MANAGER),
    )

    assert movement is None
    assert ApprovalRequest.objects.count() == 0


def test_created_by_none_is_never_gated() -> None:
    _threshold()
    variant = _stocked("50")

    adjust_stock(
        variant=variant,
        quantity_change=Decimal("-30"),
        reason="Opening balance correction",
    )

    assert get_on_hand(variant) == Decimal("20.000")
    assert ApprovalRequest.objects.count() == 0


def test_the_owner_acts_alone() -> None:
    _threshold()
    variant = _stocked("50")

    adjust_stock(
        variant=variant,
        quantity_change=Decimal("-30"),
        reason="Damaged in the rain",
        created_by=staff(User.ROLE_OWNER),
    )

    assert get_on_hand(variant) == Decimal("20.000")
    assert ApprovalRequest.objects.filter(state=ApprovalRequest.State.PENDING).count() == 0


def test_approving_the_write_off_writes_the_movement() -> None:
    _threshold()
    variant = _stocked("50")
    with pytest.raises(ApprovalRequired) as caught:
        adjust_stock(
            variant=variant,
            quantity_change=Decimal("-30"),
            reason="Damaged in the rain",
            created_by=staff(User.ROLE_MANAGER),
        )

    approved = approve_request(caught.value.request.pk, approver=staff(User.ROLE_OWNER))

    assert approved.state == ApprovalRequest.State.APPROVED
    assert get_on_hand(variant) == Decimal("20.000")


def test_the_stock_admin_page_shows_the_queued_sentence() -> None:
    _threshold()
    variant = _stocked("50")
    before = _movement_count()
    client = Client()
    client.force_login(staff(User.ROLE_MANAGER))

    response = client.post(
        reverse("admin:inventory_stockitem_adjust", args=[variant.pk]),
        {"quantity_change": "-30", "reason": "Damaged in the rain"},
    )

    assert response.status_code == 200
    assert "needs a second person" in response.content.decode()
    assert _movement_count() == before
    assert get_on_hand(variant) == Decimal("50.000")
