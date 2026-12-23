"""Payment and refund rows for orders that were paid before they were recorded.

Used by the migration, by ``manage.py backfill_order_payments`` and, for one
order, by ``payments.ensure_recorded``. Safe to repeat: it only adds what is
missing. Wallet orders get the exact amounts and moments of the wallet ledger;
for the rest the moment is not known and the row says so (``estimated``).

A cancelled order that is still "paid" gets its payment row only. Whether that
money was given back is not known, so no refund is made up.
"""
from __future__ import annotations

from decimal import Decimal

from django.db import transaction
from django.db.models import F, Q, Sum

ZERO = Decimal("0")
CENT = Decimal("0.01")
DONE = ("served", "delivered", "picked_up", "completed")


class Models:
    """The live models, or a migration's historical ones."""

    def __init__(self, get):
        self.Order = get("orders", "Order")
        self.OrderPayment = get("orders", "OrderPayment")
        self.OrderRefund = get("orders", "OrderRefund")
        self.OrderRefundPart = get("orders", "OrderRefundPart")
        self.OrderStatusHistory = get("orders", "OrderStatusHistory")
        self.LedgerTransaction = get("wallet", "LedgerTransaction")
        self.LedgerEntry = get("wallet", "LedgerEntry")


def _live() -> Models:
    from django.apps import apps

    return Models(apps.get_model)


def _sum(queryset) -> Decimal:
    return queryset.aggregate(total=Sum("amount"))["total"] or ZERO


def _ledger(m: Models, order, kind: str):
    """The order's wallet transaction of this kind, and what the customer paid or got."""
    tx = m.LedgerTransaction.objects.filter(order_id=order.id, kind=kind).order_by("created_at").first()
    if tx is None:
        return None, ZERO
    amount = _sum(m.LedgerEntry.objects.filter(transaction_id=tx.id, account__kind="customer"))
    return tx, abs(amount).quantize(CENT)


def _likely_paid_at(m: Models, order):
    """In-person money is usually taken when the order is handed over."""
    done = (
        m.OrderStatusHistory.objects.filter(order_id=order.id, status__in=DONE).order_by("timestamp")
        .values_list("timestamp", flat=True).first()
    )
    return done or order.created_at


def record_missing(order, m: Models | None = None) -> bool:
    """Add the rows ``payment_status`` says must exist. True when something was added."""
    m = m or _live()
    if order.payment_status not in ("paid", "refunded") or order.total <= 0:
        return False
    added = False
    payments = m.OrderPayment.objects.filter(order_id=order.id)
    mistakes = _sum(m.OrderRefund.objects.filter(order_id=order.id, reason="entry_mistake"))
    paid = _sum(payments) - mistakes
    if paid < order.total:
        tx, amount = _ledger(m, order, "order_payment")
        if tx is not None and payments.filter(wallet_transaction_id=tx.id).exists():
            payment = None  # the ledger's amount is the truth: nothing is missing
        elif tx is not None and amount > 0:
            payment = m.OrderPayment.objects.create(
                order_id=order.id, method="wallet", amount=amount, currency=order.currency or tx.currency,
                paid_at=tx.created_at, recorded_by_id=tx.created_by_id, wallet_transaction_id=tx.id,
            )
        else:
            payment = m.OrderPayment.objects.create(
                order_id=order.id, method=order.payment_method, amount=order.total - paid,
                currency=order.currency, paid_at=_likely_paid_at(m, order), estimated=True,
            )
        if payment is not None:
            paid += payment.amount
            added = True

    refunded = _sum(m.OrderRefund.objects.filter(order_id=order.id).exclude(reason="entry_mistake"))
    if order.payment_status == "refunded" and refunded < paid:
        tx, _ = _ledger(m, order, "order_refund")
        if tx is not None and m.OrderRefundPart.objects.filter(wallet_transaction_id=tx.id).exists():
            tx = None
        refund = m.OrderRefund.objects.create(
            order_id=order.id, amount=paid - refunded, currency=order.currency,
            reason="cancelled" if order.status == "cancelled" else "other",
            refunded_at=tx.created_at if tx else order.updated_at, estimated=tx is None,
            refunded_by_id=tx.created_by_id if tx else None,
        )
        left = refund.amount
        for payment in payments.order_by("-paid_at", "-created_at"):
            back = _sum(m.OrderRefundPart.objects.filter(payment_id=payment.id))
            amount = min(left, payment.amount - back)
            if amount <= 0:
                continue
            m.OrderRefundPart.objects.create(
                refund_id=refund.id, payment_id=payment.id, method=payment.method, amount=amount,
                wallet_transaction_id=tx.id if tx and payment.method == "wallet" else None,
            )
            left -= amount
            if left <= 0:
                break
        refunded = paid
        added = True

    if added or order.paid_amount != paid or order.refunded_amount != refunded:
        order.paid_amount, order.refunded_amount = paid, refunded
        # update(): keeps updated_at, which is part of the order's history.
        m.Order.objects.filter(pk=order.pk).update(paid_amount=paid, refunded_amount=refunded)
        return True
    return False


def missing(m: Models):
    """Orders whose recorded amounts do not cover what their status says."""
    return m.Order.objects.filter(total__gt=0).filter(
        Q(payment_status="paid", paid_amount__lt=F("total"))
        | Q(payment_status="refunded", paid_amount=0)
        | Q(payment_status="refunded", refunded_amount__lt=F("paid_amount"))
    )


def _record_plain(orders, m: Models) -> set:
    """The usual old order, many at a time: paid in person in one go, nothing
    recorded yet. Same rows as ``record_missing`` would write."""
    ids = [o.pk for o in orders if o.payment_status == "paid" and o.total > 0]
    known = set(m.OrderPayment.objects.filter(order_id__in=ids).values_list("order_id", flat=True))
    known |= set(m.LedgerTransaction.objects.filter(order_id__in=ids).values_list("order_id", flat=True))
    todo = set(ids) - known
    plain = [o for o in orders if o.pk in todo]
    done_at: dict = {}
    history = m.OrderStatusHistory.objects.filter(order_id__in=[o.pk for o in plain], status__in=DONE)
    for order_id, at in history.order_by("timestamp").values_list("order_id", "timestamp"):
        done_at.setdefault(order_id, at)
    m.OrderPayment.objects.bulk_create([
        m.OrderPayment(
            order_id=o.pk, method=o.payment_method, amount=o.total, currency=o.currency,
            paid_at=done_at.get(o.pk, o.created_at), estimated=True,
        )
        for o in plain
    ])
    found = {o.pk for o in plain}
    m.Order.objects.filter(pk__in=found).update(paid_amount=F("total"))
    return found


def run(m: Models | None = None, *, batch: int = 500) -> dict:
    m = m or _live()
    ids = list(missing(m).order_by("pk").values_list("pk", flat=True))
    done = 0
    for start in range(0, len(ids), batch):
        with transaction.atomic():
            orders = list(m.Order.objects.select_for_update().filter(pk__in=ids[start:start + batch]).order_by("pk"))
            plain = _record_plain(orders, m)
            done += len(plain)
            for order in orders:
                if order.pk not in plain:
                    done += record_missing(order, m)
    return {"orders": len(ids), "recorded": done}
