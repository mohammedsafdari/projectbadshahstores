"""Inventory app business logic: stock movements, on-hand, receipt and adjustments.

Everything that writes ``InventoryMovement`` rows goes through one private
function, ``_record_movement``, so the guards here stay single-source (ADR D43).
"""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from django.db import transaction
from django.db.models import Sum

from apps.accounts.capabilities import Capability
from apps.accounts.models import User
from apps.catalog.models import ProductVariant
from apps.core.approvals import queue_when_refused, request_or_allow
from apps.core.models import ApprovalRequest
from apps.inventory.models import InventoryMovement, Supplier

logger = logging.getLogger(__name__)

QUANTITY_PLACES = Decimal("0.001")
MAX_ABS_QUANTITY = Decimal("1000000000")
REASON_MAX_LENGTH = 200
BATCH_MAX_LENGTH = 60


class InventoryError(ValueError):
    """Base error for inventory service problems."""


class InvalidQuantityError(InventoryError):
    """The quantity passed to the service did not pass validation."""


class InsufficientStockError(InventoryError):
    """An action would take on-hand below the allowed level."""


def _clean_quantity(quantity: object, *, variant: ProductVariant) -> Decimal:
    """Validate and normalise a quantity for the given variant (ADR D43, point 3).

    Accepts Decimal or int. Rejects bool, float, str, NaN, Infinity, more than
    3 decimal places, an absolute value at or over MAX_ABS_QUANTITY, and any
    non-whole number on a packet variant. Returns the value quantised to 3
    places. The sign is checked by the caller, not here.
    """
    # bool is a subclass of int, so check it first.
    if isinstance(quantity, bool):
        raise InvalidQuantityError("Quantity must be a Decimal or int, not a boolean.")
    if isinstance(quantity, int):
        value: Decimal = Decimal(quantity)
    elif isinstance(quantity, Decimal):
        if not quantity.is_finite():
            raise InvalidQuantityError("Quantity must be a finite number.")
        value = quantity
    else:
        raise InvalidQuantityError(
            f"Quantity must be a Decimal or int, not {type(quantity).__name__!r}."
        )

    if abs(value) >= MAX_ABS_QUANTITY:
        raise InvalidQuantityError(
            f"Quantity must be less than {MAX_ABS_QUANTITY} in absolute value."
        )

    # Quantise with the same exponent the database uses, then compare. That
    # accepts Decimal("2.5000") because it is equal to Decimal("2.500").
    quantised = value.quantize(QUANTITY_PLACES)
    if value != quantised:
        raise InvalidQuantityError("Quantity must have at most 3 decimal places.")

    if not variant.is_sold_loose and value != value.to_integral_value():
        raise InvalidQuantityError("Packet variants accept whole numbers only.")

    return quantised


def _clean_text(value: str, *, name: str, max_length: int, required: bool) -> str:
    """Strip whitespace and validate a text field (ADR D43, point 3).

    ``name`` is only used in the error message, so callers can say which field
    failed. ``required`` means an empty value after stripping is an error.
    """
    cleaned = value.strip()
    if required and not cleaned:
        raise InventoryError(f"{name} must not be empty.")
    if len(cleaned) > max_length:
        raise InventoryError(f"{name} must be at most {max_length} characters.")
    return cleaned


def _lock_variant(variant: ProductVariant) -> ProductVariant:
    """Lock and reload a variant inside a transaction (ADR D43, point 2).

    It must only be called inside ``transaction.atomic()``, because
    ``select_for_update`` only makes sense while a transaction is open.
    """
    return ProductVariant.objects.select_for_update().get(pk=variant.pk)


def _sum_on_hand(variant: ProductVariant) -> Decimal:
    """Return current on-hand as the sum of the variant's movements (ADR D42)."""
    total: Any = InventoryMovement.objects.filter(
        variant_id=variant.pk,
    ).aggregate(total=Sum("quantity_change"))["total"]
    if total is None:
        return Decimal("0")
    return total


def _on_hand_by_variant(variant_ids: Sequence[int]) -> dict[int, Decimal]:
    """Current on-hand for several variants in one grouped query (ADR D42)."""
    if not variant_ids:
        return {}
    rows = (
        InventoryMovement.objects.filter(variant_id__in=list(variant_ids))
        .values("variant_id")
        .annotate(total=Sum("quantity_change"))
    )
    # A variant with no movement at all is not in the result, so the
    # comprehension gives it zero.
    return {row["variant_id"]: row["total"] or Decimal("0") for row in rows}


def get_on_hand(variant: ProductVariant) -> Decimal:
    """Current on-hand for a variant, with no lock (ADR D43, point 4)."""
    return _sum_on_hand(variant)


def _record_movement(
    *,
    variant: ProductVariant,
    movement_type: str,
    quantity_change: Decimal,
    reason: str,
    supplier: Supplier | None,
    batch_number: str,
    expiry_date: date | None,
    created_by: User | None,
) -> InventoryMovement:
    """The ONLY place that creates ``InventoryMovement`` rows (ADR D43, point 1).

    The keyword-only signature makes it awkward to call by accident from anywhere
    else, but the real guard is code review and this comment.
    """
    return InventoryMovement.objects.create(
        variant=variant,
        movement_type=movement_type,
        quantity_change=quantity_change,
        reason=reason,
        supplier=supplier,
        batch_number=batch_number,
        expiry_date=expiry_date,
        created_by=created_by,
    )


def receive_stock(
    *,
    variant: ProductVariant,
    quantity: object,
    supplier: Supplier | None = None,
    batch_number: str = "",
    expiry_date: date | None = None,
    reason: str = "",
    created_by: User | None = None,
) -> InventoryMovement:
    """Receive stock into a variant (ADR D43, point 4).

    Runs inside one transaction, locks the variant, validates everything, then
    writes one ``PURCHASE_RECEIVED`` movement. A rejected call writes nothing.
    """
    with transaction.atomic():
        locked = _lock_variant(variant)

        quantity_change = _clean_quantity(quantity, variant=locked)
        if quantity_change <= 0:
            raise InventoryError("A purchase must increase stock.")

        if supplier is not None and not supplier.is_active:
            raise InventoryError("An archived supplier cannot receive stock.")

        if expiry_date is not None:
            if isinstance(expiry_date, datetime):
                raise InventoryError("Expiry date must be a date, not a datetime.")
            if not isinstance(expiry_date, date):
                raise InventoryError(
                    f"Expiry date must be a date, not {type(expiry_date).__name__!r}."
                )

        batch_number = _clean_text(
            batch_number, name="Batch number", max_length=BATCH_MAX_LENGTH, required=False
        )
        reason = _clean_text(reason, name="Reason", max_length=REASON_MAX_LENGTH, required=False)

        return _record_movement(
            variant=locked,
            movement_type=InventoryMovement.MovementType.PURCHASE_RECEIVED,
            quantity_change=quantity_change,
            reason=reason,
            supplier=supplier,
            batch_number=batch_number,
            expiry_date=expiry_date,
            created_by=created_by,
        )


def _writeoff_value(variant: ProductVariant, quantity: Decimal) -> Decimal:
    """What stock leaving the shelf is worth at the selling price (D104).

    The shop's loss is what it would have sold the goods for, so the approval
    threshold is compared with quantity times ``selling_price``. Cost prices are
    private (D85), so they are never read here.
    """
    return (abs(quantity) * variant.selling_price).quantize(Decimal("0.01"))


@queue_when_refused
def adjust_stock(
    *,
    variant: ProductVariant,
    quantity_change: object,
    reason: str,
    created_by: User | None = None,
    approval: ApprovalRequest | None = None,
) -> InventoryMovement:
    """Adjust on-hand by a signed amount, with reason (ADR D43, point 4).

    An adjustment that removes stock is a sensitive write-off, so at or above
    the shop's threshold it waits for a second person (D104). One that adds
    stock is not gated.
    """
    with transaction.atomic():
        locked = _lock_variant(variant)

        change = _clean_quantity(quantity_change, variant=locked)
        if change == 0:
            raise InventoryError("An adjustment must change stock.")

        reason = _clean_text(reason, name="Reason", max_length=REASON_MAX_LENGTH, required=True)

        if change < 0:
            request_or_allow(
                actor=created_by,
                kind=ApprovalRequest.Kind.STOCK_WRITEOFF,
                amount=_writeoff_value(locked, change),
                capability=Capability.STOCK_WRITE,
                subject_type="catalog.productvariant",
                subject_id=locked.pk,
                parameters={
                    "variant_id": locked.pk,
                    "movement": "adjust",
                    "quantity_change": str(change),
                    "reason": reason,
                },
                note=reason,
                approval=approval,
            )

        on_hand = _sum_on_hand(locked)
        if on_hand + change < 0:
            logger.warning(
                "Adjusting variant pk=%s from %s to %s (below zero).",
                locked.pk,
                on_hand,
                on_hand + change,
            )

        return _record_movement(
            variant=locked,
            movement_type=InventoryMovement.MovementType.ADJUSTMENT,
            quantity_change=change,
            reason=reason,
            supplier=None,
            batch_number="",
            expiry_date=None,
            created_by=created_by,
        )


@queue_when_refused
def record_damage(
    *,
    variant: ProductVariant,
    quantity: object,
    reason: str,
    created_by: User | None = None,
    approval: ApprovalRequest | None = None,
) -> InventoryMovement:
    """Record damage as a negative movement (ADR D43, points 4 and 5).

    Damage always removes stock, so it is always valued and gated (D104).
    """
    with transaction.atomic():
        locked = _lock_variant(variant)

        qty = _clean_quantity(quantity, variant=locked)
        if qty <= 0:
            raise InventoryError("Damage must remove a positive amount of stock.")

        reason = _clean_text(reason, name="Reason", max_length=REASON_MAX_LENGTH, required=True)

        request_or_allow(
            actor=created_by,
            kind=ApprovalRequest.Kind.STOCK_WRITEOFF,
            amount=_writeoff_value(locked, -qty),
            capability=Capability.STOCK_WRITE,
            subject_type="catalog.productvariant",
            subject_id=locked.pk,
            parameters={
                "variant_id": locked.pk,
                "movement": "damage",
                "quantity": str(qty),
                "reason": reason,
            },
            note=reason,
            approval=approval,
        )

        on_hand = _sum_on_hand(locked)
        if on_hand < 0:
            raise InsufficientStockError("Cannot record damage when on-hand is already negative.")
        if qty > on_hand:
            raise InsufficientStockError(f"Requested damage of {qty} exceeds on-hand {on_hand}.")

        return _record_movement(
            variant=locked,
            movement_type=InventoryMovement.MovementType.DAMAGE,
            quantity_change=-qty,
            reason=reason,
            supplier=None,
            batch_number="",
            expiry_date=None,
            created_by=created_by,
        )


@queue_when_refused
def count_stock(
    *,
    variant: ProductVariant,
    counted_quantity: object,
    reason: str,
    created_by: User | None = None,
    approval: ApprovalRequest | None = None,
) -> InventoryMovement | None:
    """Count stock and adjust to the counted value when it differs (ADR D43, point 4).

    A count that finds less than the books is a write-off by another name, so it
    is gated exactly like an adjustment (D104).
    """
    with transaction.atomic():
        locked = _lock_variant(variant)

        counted = _clean_quantity(counted_quantity, variant=locked)
        if counted < 0:
            raise InventoryError("A counted quantity cannot be negative.")

        reason = _clean_text(reason, name="Reason", max_length=REASON_MAX_LENGTH, required=True)

        on_hand = _sum_on_hand(locked)
        difference = counted - on_hand
        if difference == 0:
            return None

        # Re-validate the difference so a fractional on-hand on a packet variant
        # raises InvalidQuantityError instead of writing a bad movement.
        difference = _clean_quantity(difference, variant=locked)

        if difference < 0:
            request_or_allow(
                actor=created_by,
                kind=ApprovalRequest.Kind.STOCK_WRITEOFF,
                amount=_writeoff_value(locked, difference),
                capability=Capability.STOCK_WRITE,
                subject_type="catalog.productvariant",
                subject_id=locked.pk,
                parameters={
                    "variant_id": locked.pk,
                    "movement": "count",
                    "counted_quantity": str(counted),
                    "reason": reason,
                },
                note=reason,
                approval=approval,
            )

        return _record_movement(
            variant=locked,
            movement_type=InventoryMovement.MovementType.ADJUSTMENT,
            quantity_change=difference,
            reason=reason,
            supplier=None,
            batch_number="",
            expiry_date=None,
            created_by=created_by,
        )


@dataclass(frozen=True)
class StockMovementLine:
    """One variant and amount for a movement that leaves or returns stock."""

    variant_id: int
    quantity: Decimal


def _write_movements(
    *,
    lines: Sequence[StockMovementLine],
    movement_type: str,
    sign: int,
    reason: str,
    created_by: User | None,
) -> list[InventoryMovement]:
    """Write one movement per line, locking the variants in ascending pk order.

    The lock order is the fixed one of the whole system (D43, D67): the
    variants are locked by ascending ``pk``, so two sales of overlapping
    items cannot deadlock each other. A sale never takes the on-hand below
    zero (D8); a return only adds stock.
    """
    if not lines:
        raise InventoryError("A stock movement needs at least one line.")
    variant_ids = [line.variant_id for line in lines]
    if len(set(variant_ids)) != len(variant_ids):
        raise InventoryError("A variant may appear only once per movement.")

    with transaction.atomic():
        variants = {
            variant.pk: variant for variant in ProductVariant.objects.filter(pk__in=variant_ids)
        }
        if set(variants) != set(variant_ids):
            raise InventoryError("One or more variants do not exist.")

        locked: dict[int, ProductVariant] = {}
        for variant_id in sorted(variant_ids):
            locked[variant_id] = _lock_variant(variants[variant_id])

        cleaned_reason = _clean_text(
            reason, name="Reason", max_length=REASON_MAX_LENGTH, required=False
        )

        on_hand = _on_hand_by_variant(variant_ids)
        movements: list[InventoryMovement] = []
        for line in lines:
            variant = locked[line.variant_id]
            quantity = _clean_quantity(line.quantity, variant=variant)
            if quantity <= 0:
                raise InventoryError("A stock movement needs a quantity above zero.")
            if sign < 0 and on_hand[line.variant_id] < quantity:
                raise InsufficientStockError(
                    f"Only {on_hand[line.variant_id]} of variant {line.variant_id} is in stock."
                )
            movements.append(
                _record_movement(
                    variant=variant,
                    movement_type=movement_type,
                    # ``sign`` is -1 for a sale and 1 for a return.
                    quantity_change=quantity * sign,
                    reason=cleaned_reason,
                    supplier=None,
                    batch_number="",
                    expiry_date=None,
                    created_by=created_by,
                )
            )
        return movements


def record_sales(
    *,
    lines: Sequence[StockMovementLine],
    reason: str = "",
    created_by: User | None = None,
) -> list[InventoryMovement]:
    """Record one ``SALE`` movement per line: the stock leaves the shop (D79).

    This is the single writer the reservation code has been waiting for
    (D7, D63): the order service calls it inside the same transaction that
    consumes the hold, so the ledger and the hold always agree.
    """
    return _write_movements(
        lines=lines,
        movement_type=InventoryMovement.MovementType.SALE,
        sign=-1,
        reason=reason,
        created_by=created_by,
    )


def record_returns(
    *,
    lines: Sequence[StockMovementLine],
    reason: str = "",
    created_by: User | None = None,
) -> list[InventoryMovement]:
    """Record one ``RETURN`` movement per line: the stock comes back (D79).

    A cancelled order that had already been sent out gives its goods back to
    the shop this way.
    """
    return _write_movements(
        lines=lines,
        movement_type=InventoryMovement.MovementType.RETURN,
        sign=1,
        reason=reason,
        created_by=created_by,
    )
