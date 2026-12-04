"""Core app models: small abstract base classes shared by other apps and the
AuditLog append-only audit row.

Abstract models (``abstract = True``) create no database table of their
own. Their fields are copied into every model that inherits from them.
"""

from collections.abc import Iterable
from datetime import time, timedelta
from decimal import Decimal
from typing import Any

from django.conf import settings
from django.core.cache import cache
from django.db import models


class TimeStampedModel(models.Model):
    """Adds created_at / updated_at to any model that inherits from it."""

    # auto_now_add: set once, when the row is first created.
    created_at = models.DateTimeField(auto_now_add=True)
    # auto_now: refreshed on every save().
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class AppendOnlyError(RuntimeError):
    """Raised when code tries to change or delete a row that is append-only."""


class AuditLogQuerySet(models.QuerySet["AuditLog"]):
    def update(self, **kwargs: Any) -> int:
        raise AppendOnlyError("Audit log entries cannot be updated.")

    def delete(self) -> tuple[int, dict[str, int]]:
        raise AppendOnlyError("Audit log entries cannot be deleted.")

    def bulk_update(
        self,
        objs: Iterable["AuditLog"],
        fields: Iterable[str],
        batch_size: int | None = None,
    ) -> int:
        raise AppendOnlyError("Audit log entries cannot be bulk-updated.")


class AuditLog(models.Model):
    """Append-only audit rows: who changed what on which target and when.

    Stock movements are recorded in InventoryMovement (D42/D43), not here.
    This records changes to ProductVariant fields such as mrp, selling_price,
    cost_price, gst_rate_percent and is_active (D44).
    """

    # ``settings.AUTH_USER_MODEL`` is the dotted path the project chose for
    # its user class (for example "accounts.User"). Django resolves it at
    # runtime, so this FK always points at the right model even if the app
    # name changes.
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="audit_entries",
    )
    # ``null=True`` lets imports and system actions leave the actor blank.
    # ``SET_NULL`` means when the actor user is deleted, the audit row stays
    # and the FK is set to NULL instead of being deleted or raising an error.

    action = models.CharField(max_length=40)
    # Lower-case "app_label.model" so lookups are consistent.
    target_type = models.CharField(max_length=100)
    # Text, not an integer field, so any key type (int, UUID, str) fits.
    target_id = models.CharField(max_length=64)
    # ``default=dict`` passes the dict factory itself, not a shared ``{}``.
    # With ``default={}`` every new row would share the same dict object,
    # which is a classic Python gotcha. ``default=dict`` gives each row its
    # own empty dict.
    changes = models.JSONField(default=dict, blank=True)
    note = models.CharField(max_length=200, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = AuditLogQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(
                fields=["target_type", "target_id", "created_at"],
                name="core_audit_target_idx",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.action} {self.target_type} {self.target_id}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise AppendOnlyError("Audit log entries cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> tuple[int, dict[str, int]]:
        raise AppendOnlyError("Audit log entries cannot be deleted.")


class SecurityEvent(models.Model):
    """One durable security event: a sign-in, a refusal, a change (D103).

    The log line from ``apps.core.security_log`` says the same thing, but a log
    file is rotated and lost. These rows are the owner-readable trail. No IP
    address and no phone number are stored: ``detail`` is a short reason such
    as ``idle`` or a capability name, and nothing else is put in it.

    The event name, ``user`` and ``detail`` are filled by
    ``record_security_event``; a caller never writes a row directly, which is
    what keeps the forbidden-field rule in one place.
    """

    # ``db_index=True`` on the date is the index Slice 62's nightly purge and
    # this admin's newest-first list both need.
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    event = models.CharField(max_length=48, db_index=True)
    # ``SET_NULL`` keeps the event when the account is removed: a refusal that
    # matters must not disappear with the row it names (and a user deleted by
    # mistake is exactly the kind of event the owner wants to read).
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="security_events",
    )
    detail = models.CharField(max_length=40, blank=True, default="")

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(fields=["event", "created_at"], name="core_security_event_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.event} at {self.created_at}"


# How long a queued sensitive action waits for a second person (D104).
APPROVAL_EXPIRY_HOURS = 48


def approval_expiry(now=None):
    """The moment a request created now stops being approvable (48 hours)."""
    # Imported here so the module stays importable before Django is set up.
    from django.utils import timezone

    return (now if now is not None else timezone.now()) + timedelta(hours=APPROVAL_EXPIRY_HOURS)


class ArchivableModel(models.Model):
    """Adds an is_active flag so rows are archived instead of deleted."""

    is_active = models.BooleanField(default=True)

    class Meta:
        abstract = True


# The one ShopSettings row always has this primary key (D58).
SHOP_SETTINGS_PK = 1

# The cache key that every save clears; get_shop_settings() reads through it.
SHOP_SETTINGS_CACHE_KEY = "core.shopsettings"


class ShopSettings(TimeStampedModel):
    """The shop-wide settings: exactly one row, always pk 1 (D58).

    Money is ``Decimal``, never float. Every text field may be blank, because
    the real GSTIN, FSSAI number and addresses come from the owner later and
    must never be guessed into a public repository.
    """

    shop_name = models.CharField(max_length=200, blank=True, default="")
    address = models.TextField(blank=True, default="")
    phone = models.CharField(max_length=20, blank=True, default="")
    # The shop's WhatsApp number; blank means the order page button is hidden.
    whatsapp_number = models.CharField(max_length=20, blank=True, default="")
    email = models.EmailField(blank=True, default="")
    gstin = models.CharField(max_length=15, blank=True, default="")
    fssai_number = models.CharField(max_length=14, blank=True, default="")
    fssai_expiry = models.DateField(null=True, blank=True)
    grievance_officer_name = models.CharField(max_length=200, blank=True, default="")
    grievance_officer_phone = models.CharField(max_length=20, blank=True, default="")
    grievance_officer_email = models.EmailField(blank=True, default="")
    minimum_order_value = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("200.00")
    )
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("30.00"))
    # The GST rate inside the delivery fee, used by the tax invoice (D80).
    # REVIEW CAREFULLY: the rate is a business fact and is NOT confirmed yet.
    delivery_fee_gst_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("18.00"),
        help_text="UNCONFIRMED: ask your CA",
    )
    free_delivery_threshold = models.DecimalField(
        max_digits=10, decimal_places=2, default=Decimal("500.00")
    )
    cod_cap = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal("2000.00"))
    # The percent kept when a customer cancels a paid online order (D78). The
    # default is zero: the shop returns the whole payment until the owner
    # decides otherwise. The allowed range is 0 to 10.
    refund_fee_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=Decimal("0.00"),
        help_text="Percent kept from a customer-cancelled online refund (0 to 10).",
    )
    # Stored as a wall-clock time and compared in settings.TIME_ZONE (D58).
    same_day_cutoff = models.TimeField(default=time(17, 0))
    reservation_minutes = models.IntegerField(default=15)
    online_stock_buffer = models.IntegerField(default=0)
    # Blank means "not configured yet": the Phase 5 number-series slice decides.
    order_number_prefix = models.CharField(max_length=20, blank=True, default="")
    invoice_number_prefix = models.CharField(max_length=20, blank=True, default="")
    is_published = models.BooleanField(default=False)
    # The two SMS budgets and the pause switch (D102). Both counts are read
    # from the OtpChallenge rows that were really sent, so a restart cannot
    # reset them; these numbers only say where the line is.
    otp_phone_daily_cap = models.PositiveSmallIntegerField(
        default=8,
        help_text="Code requests allowed for one phone in 24 hours.",
    )
    otp_shop_daily_ceiling = models.PositiveIntegerField(
        default=300,
        help_text="Code requests allowed for the whole shop in 24 hours.",
    )
    # The owner's stop switch: no code is sent while this is on, but a
    # password login still works.
    otp_codes_paused = models.BooleanField(default=False)
    # A sensitive action at or above this amount needs a second person (D104).
    # Zero means every sensitive action by a non-owner needs approval.
    sensitive_action_threshold = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("2000.00"),
        help_text=(
            "A refund, credit or stock write-off at or above this amount needs "
            "approval. Zero means every one of them does."
        ),
    )

    class Meta:
        verbose_name_plural = "shop settings"
        constraints = [
            # A CheckConstraint on the key makes a second row impossible.
            models.CheckConstraint(
                condition=models.Q(pk=SHOP_SETTINGS_PK),
                name="core_shopsettings_singleton",
            ),
            models.CheckConstraint(
                condition=models.Q(minimum_order_value__gte=0),
                name="core_shopsettings_minimum_order_value_gte_0",
            ),
            models.CheckConstraint(
                condition=models.Q(delivery_fee__gte=0),
                name="core_shopsettings_delivery_fee_gte_0",
            ),
            # The delivery-fee GST rate is a percentage between 0 and 100.
            models.CheckConstraint(
                condition=models.Q(delivery_fee_gst_percent__gte=0),
                name="core_shopsettings_delivery_fee_gst_gte_0",
            ),
            models.CheckConstraint(
                condition=models.Q(delivery_fee_gst_percent__lte=100),
                name="core_shopsettings_delivery_fee_gst_lte_100",
            ),
            models.CheckConstraint(
                condition=models.Q(free_delivery_threshold__gte=0),
                name="core_shopsettings_free_delivery_threshold_gte_0",
            ),
            models.CheckConstraint(
                condition=models.Q(cod_cap__gte=0),
                name="core_shopsettings_cod_cap_gte_0",
            ),
            models.CheckConstraint(
                condition=models.Q(refund_fee_percent__gte=0),
                name="core_shopsettings_refund_fee_percent_gte_0",
            ),
            models.CheckConstraint(
                condition=models.Q(refund_fee_percent__lte=10),
                name="core_shopsettings_refund_fee_percent_lte_10",
            ),
            models.CheckConstraint(
                condition=models.Q(reservation_minutes__gt=0),
                name="core_shopsettings_reservation_minutes_gt_0",
            ),
            models.CheckConstraint(
                condition=models.Q(online_stock_buffer__gte=0),
                name="core_shopsettings_online_stock_buffer_gte_0",
            ),
            # A budget of zero would stop every code, which is what the pause
            # switch is for, so both numbers must be at least one.
            models.CheckConstraint(
                condition=models.Q(otp_phone_daily_cap__gte=1),
                name="core_shopsettings_otp_phone_daily_cap_gte_1",
            ),
            models.CheckConstraint(
                condition=models.Q(otp_shop_daily_ceiling__gte=1),
                name="core_shopsettings_otp_shop_daily_ceiling_gte_1",
            ),
            # Zero is allowed (it means "approve everything"); negative is not.
            models.CheckConstraint(
                condition=models.Q(sensitive_action_threshold__gte=0),
                name="core_shopsettings_sensitive_threshold_gte_0",
            ),
        ]

    def __str__(self) -> str:
        return self.shop_name or "Shop settings"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Save the row and drop the cached copy (D58).

        The override holds no business logic: its only job is to make sure no
        write can leave a stale cache entry behind.
        """
        super().save(*args, **kwargs)
        cache.delete(SHOP_SETTINGS_CACHE_KEY)

    @classmethod
    def load(cls) -> "ShopSettings":
        """Return the one row, creating it with the defaults the first time."""
        # get_or_create returns a pair (object, created); we only need the object.
        row, _created = cls.objects.get_or_create(pk=SHOP_SETTINGS_PK)
        return row


class ApprovalRequest(TimeStampedModel):
    """One sensitive action waiting for a second person, or one that ran (D104).

    The row is created instead of the action: the service that would have moved
    money or stock asks ``apps.core.approvals`` first, and that module either
    lets the action run (writing an already-approved row) or stores a PENDING
    row and raises. The action itself runs later, inside the approver's own
    request, through the same service.

    The subject is stored as a type and an id, the same shape ``AuditLog``
    uses, because one request may point at an order, a customer or a variant and
    a foreign key cannot point at three models at once.
    """

    class Kind(models.TextChoices):
        REFUND = "REFUND", "Refund an online payment"
        REFUND_BY_HAND = "REFUND_BY_HAND", "Refund marked paid by hand"
        CREDIT_PAYMENT = "CREDIT_PAYMENT", "Credit payment"
        CREDIT_LIMIT = "CREDIT_LIMIT", "Credit limit raised"
        STOCK_WRITEOFF = "STOCK_WRITEOFF", "Stock written off"

    class State(models.TextChoices):
        PENDING = "PENDING", "Waiting for approval"
        APPROVED = "APPROVED", "Approved and run"
        REJECTED = "REJECTED", "Rejected"
        EXPIRED = "EXPIRED", "Expired"
        FAILED = "FAILED", "Approved, but the action could not run"

    kind = models.CharField(max_length=20, choices=Kind.choices)
    # "orders.order", "accounts.user", "payments.payment" or
    # "catalog.productvariant", exactly like AuditLog.target_type.
    subject_type = models.CharField(max_length=100)
    subject_id = models.CharField(max_length=64)
    amount = models.DecimalField(max_digits=12, decimal_places=2)
    # Everything the action needs to run again later (ids, a chosen kind, the
    # limit). JSON holds no Decimal, so money is stored as a string here.
    parameters = models.JSONField(default=dict, blank=True)
    note = models.CharField(max_length=200)
    requester = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="approval_requests",
    )
    # The capability the action itself needs, so the approver must hold it too.
    capability = models.CharField(max_length=30)
    state = models.CharField(max_length=10, choices=State.choices, default=State.PENDING)
    decider = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="approval_decisions",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    executed_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(default=approval_expiry)
    failure_reason = models.CharField(max_length=200, blank=True, default="")

    class Meta:
        ordering = ["-created_at", "-id"]
        indexes = [
            models.Index(
                fields=["state", "created_at"],
                name="core_approval_state_idx",
            ),
            # The 24-hour sum and the "is this a retry?" lookup both search by
            # requester, kind and subject.
            models.Index(
                fields=["requester", "kind", "subject_id"],
                name="core_approval_requester_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gte=0),
                name="core_approval_amount_gte_0",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.amount} ({self.state})"


class NumberSeriesCounter(TimeStampedModel):
    """The last number used for one prefix in one financial year (D14, D64).

    The row is created on first use and then locked with ``select_for_update()``
    in ``apps/core/numbering.py``, so two orders can never take the same number.
    The prefix is a parameter, not a constant, so invoices can reuse the table.
    """

    prefix = models.CharField(max_length=20)
    # The label looks like "26-27" (see financial_year_label).
    financial_year = models.CharField(max_length=5)
    last_number = models.PositiveIntegerField(default=0)

    class Meta:
        constraints = [
            # One counter per prefix and financial year.
            models.UniqueConstraint(
                fields=["prefix", "financial_year"],
                name="numberseries_unique_prefix_year",
            ),
            models.CheckConstraint(
                condition=models.Q(last_number__gte=0),
                name="numberseries_last_number_gte_0",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.prefix}/{self.financial_year}: {self.last_number}"
