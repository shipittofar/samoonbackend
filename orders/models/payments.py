"""Money received for orders and given back.

Append-only: a payment or refund is never edited or deleted. A wrong payment is
undone by a refund with the reason ``entry_mistake``; money given back is a
refund with its own time, reason and person. ``Order.paid_amount``,
``refunded_amount``, ``payment_status`` and ``payment_method`` are worked out
from these rows (``orders.services.payments``), which is the only code that
writes them.
"""
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone


class RefundReason(models.TextChoices):
    CANCELLED = "cancelled", "Order cancelled"
    CUSTOMER_REQUEST = "customer_request", "Customer request"
    WRONG_ITEM = "wrong_item", "Wrong item"
    QUALITY = "quality", "Quality problem"
    PRICE_CORRECTION = "price_correction", "Price correction"
    # No money goes back: the payment never happened as recorded.
    ENTRY_MISTAKE = "entry_mistake", "Payment recorded by mistake"
    OTHER = "other", "Other"


class AppendOnlyError(TypeError):
    """Someone tried to change or delete a financial record."""


class AppendOnlyQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError(f"{self.model.__name__} rows are never changed.")

    def bulk_update(self, objs, fields, batch_size=None):
        raise AppendOnlyError(f"{self.model.__name__} rows are never changed.")

    def delete(self):
        raise AppendOnlyError(f"{self.model.__name__} rows are never deleted.")


class AppendOnlyModel(models.Model):
    objects = AppendOnlyQuerySet.as_manager()

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise AppendOnlyError(f"{type(self).__name__} rows are never changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError(f"{type(self).__name__} rows are never deleted.")


class OrderPayment(AppendOnlyModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey("orders.Order", on_delete=models.PROTECT, related_name="payments")
    method = models.CharField(max_length=20)  # orders.PaymentMethod
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    currency = models.CharField(max_length=10, blank=True, default="")
    paid_at = models.DateTimeField(default=timezone.now)
    # True when the real moment (or person) is not known: orders marked paid
    # before payments were recorded.
    estimated = models.BooleanField(default=False)
    reference = models.CharField(max_length=100, blank=True, default="")
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    wallet_transaction = models.OneToOneField(
        "wallet.LedgerTransaction", null=True, blank=True, on_delete=models.PROTECT, related_name="order_payment"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "order_payment"
        ordering = ["paid_at", "created_at"]
        indexes = [models.Index(fields=["paid_at"], name="order_payment_paid_at")]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="order_payment_positive")]

    def __str__(self):
        return f"{self.method} {self.amount} {self.currency} for {self.order_id}"


class OrderRefund(AppendOnlyModel):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    order = models.ForeignKey("orders.Order", on_delete=models.PROTECT, related_name="refunds")
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    currency = models.CharField(max_length=10, blank=True, default="")
    reason = models.CharField(max_length=20, choices=RefundReason.choices)
    note = models.CharField(max_length=500, blank=True, default="")
    refunded_at = models.DateTimeField(default=timezone.now)
    estimated = models.BooleanField(default=False)
    refunded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "order_refund"
        ordering = ["refunded_at", "created_at"]
        indexes = [models.Index(fields=["refunded_at"], name="order_refund_at")]
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="order_refund_positive")]

    def __str__(self):
        return f"refund {self.amount} {self.currency} for {self.order_id} ({self.reason})"


class OrderRefundPart(AppendOnlyModel):
    """Which payment the money came from, and how it went back."""

    refund = models.ForeignKey(OrderRefund, on_delete=models.PROTECT, related_name="parts")
    payment = models.ForeignKey(OrderPayment, on_delete=models.PROTECT, related_name="refund_parts")
    method = models.CharField(max_length=20)
    amount = models.DecimalField(max_digits=18, decimal_places=2)
    wallet_transaction = models.OneToOneField(
        "wallet.LedgerTransaction", null=True, blank=True, on_delete=models.PROTECT, related_name="order_refund_part"
    )

    class Meta:
        db_table = "order_refund_part"
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="order_refund_part_positive")]


class OrderRefundLine(AppendOnlyModel):
    """Which dishes a refund was for (none when it was for an amount)."""

    refund = models.ForeignKey(OrderRefund, on_delete=models.PROTECT, related_name="lines")
    order_item = models.ForeignKey("orders.OrderItem", on_delete=models.PROTECT, related_name="refund_lines")
    quantity = models.PositiveIntegerField()
    amount = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        db_table = "order_refund_line"
        constraints = [models.CheckConstraint(condition=Q(quantity__gt=0), name="order_refund_line_positive")]


class OrderRequestKey(models.Model):
    """A request that was carried out: the same key again returns its order
    instead of doing it twice (``orders.services.idempotency``)."""

    # "<action>:<user id>:<key sent by the client>"
    key = models.CharField(max_length=200, unique=True)
    fingerprint = models.CharField(max_length=64)
    order = models.ForeignKey("orders.Order", null=True, on_delete=models.CASCADE, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "order_request_key"
