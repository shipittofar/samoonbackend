"""Cancelled orders whose money still has to go back to the customer: neither
revenue (the order is cancelled) nor refunded (nothing went back yet).

``REFUND_DUE`` and ``DUE_AMOUNT`` say in SQL what ``Order.refund_due_amount`` says
for one order."""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from django.db.models import Case, Count, F, Min, OuterRef, Q, Subquery, Sum, When

from orders.models import Order, OrderStatus, OrderStatusHistory, PaymentStatus

# Marked paid before payments were recorded: the whole total was paid.
_UNRECORDED = Q(payment_status=PaymentStatus.PAID, paid_amount=0)
REFUND_DUE = Q(status=OrderStatus.CANCELLED) & ~Q(payment_status=PaymentStatus.REFUNDED) & (
    Q(paid_amount__gt=F("refunded_amount")) | (_UNRECORDED & Q(total__gt=F("refunded_amount"))))
DUE_AMOUNT = Case(When(_UNRECORDED, then=F("total")), default=F("paid_amount")) - F("refunded_amount")


def summary(*, user, tenant_id, branch_id=None) -> dict:
    """For the branches where this person sees orders."""
    from orders.services.orders_bll import OrdersBusinessLogicLayer
    from orders.services.payments import may_refund
    from tenants.models import Branch

    orders = OrdersBusinessLogicLayer().list_orders_for_console_tenant(
        user=user, tenant_id=tenant_id, branch_id=branch_id, refund_due=True)
    cancelled = OrderStatusHistory.objects.filter(
        order=OuterRef("pk"), status=OrderStatus.CANCELLED).order_by("-timestamp").values("timestamp")[:1]
    rows = (
        Order.objects.filter(pk__in=orders.order_by().values("pk")).annotate(since=Subquery(cancelled))
        .values("branch_id", "currency").annotate(amount=Sum(DUE_AMOUNT), n=Count("id"), oldest=Min("since")).order_by()
    )
    branches = {b.pk: b for b in Branch.objects.filter(pk__in={r["branch_id"] for r in rows})}
    totals: dict = defaultdict(Decimal)
    for r in rows:
        totals[r["currency"] or branches[r["branch_id"]].currency or ""] += r["amount"]
    return {
        "orders": sum(r["n"] for r in rows),
        "totals": [{"currency": c, "amount": str(a)} for c, a in sorted(totals.items())],
        "oldest": min((r["oldest"] for r in rows if r["oldest"]), default=None),
        "branches": [
            {"branch_id": str(r["branch_id"]), "branch_name": branches[r["branch_id"]].name, "orders": r["n"],
             "currency": r["currency"] or branches[r["branch_id"]].currency or "", "amount": str(r["amount"]),
             "oldest": r["oldest"], "can_refund": may_refund(user, branches[r["branch_id"]])}
            for r in sorted(rows, key=lambda r: branches[r["branch_id"]].name)
        ],
    }
