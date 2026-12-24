"""Taking and giving back money for orders: the only code that writes
``OrderPayment`` / ``OrderRefund`` and the money fields worked out from them.

* A payment is money received, with its method, moment and person. An order can
  have several (part cash, part card).
* A refund is money given back, with a reason; for the whole, for dishes or for
  an amount; also after the order was handed over. Wallet money goes back to the
  wallet; money taken in person goes back in person.
* Delivery and payment are separate: neither changes the other.
* Cancelling is not a way around ``payments.refund``. When staff cancel, money
  goes back (wallet) or is recorded as given back (in person) only when that
  person may give refunds; otherwise the order stays "to be refunded"
  (``Order.refund_due_amount``) until someone who may does it. A customer who
  cancels in time, and an order nobody accepted, get the wallet money at once:
  no member of staff decides there.

Every function that writes expects the order row locked in the caller's
transaction (``get_order_by_public_id_for_update``) or locks it itself.
"""
from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied

from core.exceptions import PaymentNotAllowedException, RefundNotAllowedException
from orders.models import (
    Order,
    OrderPayment,
    OrderRefund,
    OrderRefundLine,
    OrderRefundPart,
    OrderStatus,
    PaymentMethod,
    PaymentStatus,
    RefundReason,
)
from orders.services import payment_backfill

logger = logging.getLogger(__name__)

ZERO = Decimal("0")
CENT = Decimal("0.01")
IN_PERSON = (PaymentMethod.CASH, PaymentMethod.CARD)


def _cents(value) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def _sum(queryset) -> Decimal:
    return queryset.aggregate(total=Sum("amount"))["total"] or ZERO


# ── State ────────────────────────────────────────────────────────────────────


def ensure_recorded(order: Order) -> None:
    """Orders marked paid without rows (before this existed, or by an older
    version during a release) get them first."""
    payment_backfill.record_missing(order)


def sync(order: Order) -> None:
    """Work the order's money fields out from its rows."""
    refunds = OrderRefund.objects.filter(order=order)
    mistakes = _sum(refunds.filter(reason=RefundReason.ENTRY_MISTAKE))
    paid = _sum(OrderPayment.objects.filter(order=order)) - mistakes
    refunded = _sum(refunds.exclude(reason=RefundReason.ENTRY_MISTAKE))
    if paid > 0 and refunded >= paid:
        status = PaymentStatus.REFUNDED
    elif paid > 0 and paid >= order.total:
        status = PaymentStatus.PAID
    else:
        status = PaymentStatus.PENDING
    order.paid_amount, order.refunded_amount, order.payment_status = paid, refunded, status
    method = _main_method(order)
    if method:
        order.payment_method = method
    order.save(update_fields=["paid_amount", "refunded_amount", "payment_status", "payment_method", "updated_at"])


def _open_payments(order: Order) -> list[tuple[OrderPayment, Decimal]]:
    """Payments with what is left of each after refunds, newest first."""
    rows = OrderPayment.objects.filter(order=order).order_by("-paid_at", "-created_at")
    back = dict(
        OrderRefundPart.objects.filter(payment__order=order).values_list("payment").annotate(total=Sum("amount"))
        .values_list("payment", "total")
    )
    return [(p, p.amount - back.get(p.id, ZERO)) for p in rows if p.amount > back.get(p.id, ZERO)]


def _main_method(order: Order) -> str | None:
    """``payment_method`` holds one value: with several, the one most was paid with."""
    voided = set(
        OrderRefundPart.objects.filter(payment__order=order, refund__reason=RefundReason.ENTRY_MISTAKE)
        .values_list("payment_id", flat=True)
    )
    by_method: dict[str, Decimal] = {}
    for p in OrderPayment.objects.filter(order=order):
        if p.id not in voided:
            by_method[p.method] = by_method.get(p.method, ZERO) + p.amount
    return max(by_method, key=by_method.get) if by_method else None


# ── Taking money ─────────────────────────────────────────────────────────────


def record_wallet_payment(order: Order) -> None:
    """After ``wallet.pay_order``: its ledger transaction becomes the order's payment row."""
    ensure_recorded(order)


def record_payments(order: Order, rows: list[dict], *, actor) -> None:
    """``rows``: [{"method", "amount", "reference"?}]; the order is locked."""
    if order.status == OrderStatus.CANCELLED:
        raise PaymentNotAllowedException("This order was cancelled.")
    if order.payment_method not in IN_PERSON:
        raise PaymentNotAllowedException("Only cash or card orders are paid in person.")
    ensure_recorded(order)
    due = order.due_amount
    total = sum((_cents(r["amount"]) for r in rows), ZERO)
    if due <= 0:
        raise PaymentNotAllowedException("Nothing is left to pay on this order.")
    if total > due:
        raise PaymentNotAllowedException(f"More than what is left to pay ({due}).")
    now = timezone.now()
    for row in rows:
        amount = _cents(row["amount"])
        if row["method"] not in IN_PERSON or amount <= 0:
            raise PaymentNotAllowedException("Paid in person: cash or card, more than zero.")
        OrderPayment.objects.create(
            order=order, method=row["method"], amount=amount, currency=order.currency, paid_at=now,
            reference=(row.get("reference") or "").strip()[:100], recorded_by=actor,
        )
    sync(order)


def record_rest(order: Order, *, method: str, actor) -> None:
    """Everything still unpaid, in one payment (the "paid" button)."""
    if order.total <= 0:  # nothing to receive: no payment row
        order.payment_status = PaymentStatus.PAID
        order.payment_method = method
        order.save(update_fields=["payment_status", "payment_method", "updated_at"])
        return
    record_payments(order, [{"method": method, "amount": order.due_amount}], actor=actor)


# ── Giving money back ────────────────────────────────────────────────────────


def refundable(order: Order) -> Decimal:
    return max(order.paid_amount - order.refunded_amount, ZERO)


def _lines_worth(order: Order, items: list[dict], left: Decimal) -> list[tuple]:
    """[(order_item, quantity, amount)]: each dish's share of what was charged,
    tax, service and discount included."""
    lines = {line.id: line for line in order.items.all()}
    before = dict(
        OrderRefundLine.objects.filter(refund__order=order).values_list("order_item").annotate(n=Sum("quantity"))
        .values_list("order_item", "n")
    )
    wanted: dict[int, int] = {}
    for item in items:
        wanted[item["item_id"]] = wanted.get(item["item_id"], 0) + item["quantity"]
    result = []
    for item_id, quantity in wanted.items():
        line = lines.get(item_id)
        if line is None:
            raise RefundNotAllowedException("An item is not on this order.")
        done = before.get(item_id, 0)
        if done + quantity > line.quantity:
            raise RefundNotAllowedException(f"Only {line.quantity - done} of '{line.name}' can still be refunded.")

        def worth(n: int) -> Decimal:
            if not order.subtotal:
                return ZERO
            return _cents(line.total_price * n * order.total / (line.quantity * order.subtotal))

        result.append([line, quantity, worth(done + quantity) - worth(done)])
    # The last dishes take the rounding cents, when only dishes were refunded so far.
    everything = all(before.get(i, 0) + wanted.get(i, 0) >= line.quantity for i, line in lines.items())
    only_lines = not OrderRefund.objects.filter(order=order, lines__isnull=True).exclude(
        reason=RefundReason.ENTRY_MISTAKE
    ).exists()
    if everything and only_lines and order.paid_amount >= order.total:
        result[-1][2] += left - sum((r[2] for r in result), ZERO)
    # Never more than what is left (some of it may have gone back as an amount).
    for row in result:
        row[2] = min(row[2], left)
        left -= row[2]
    return [tuple(r) for r in result]


def _plan(order: Order, *, reason: str, items=None, amount=None) -> tuple[Decimal, list[tuple]]:
    """What a refund would give back; refuses what is not allowed."""
    left = refundable(order)
    if left <= 0:
        raise RefundNotAllowedException("Nothing is left to refund on this order.")
    if reason == RefundReason.ENTRY_MISTAKE:
        if items or amount is not None:
            raise RefundNotAllowedException("A payment recorded by mistake is undone as a whole.")
        if order.status == OrderStatus.CANCELLED or order.refunded_amount > 0:
            raise RefundNotAllowedException("Money was already refunded, or the order was cancelled; choose another reason.")
        if OrderPayment.objects.filter(order=order).exclude(method__in=IN_PERSON).exists():
            raise RefundNotAllowedException("A wallet payment cannot be a recording mistake.")
        return left, []
    if items:
        lines = _lines_worth(order, items, left)
        total = sum((l[2] for l in lines), ZERO)
        if total <= 0:
            raise RefundNotAllowedException("These items have nothing left to refund.")
        return total, lines
    if amount is not None:
        value = _cents(amount)
        if value <= 0:
            raise RefundNotAllowedException("The amount must be more than zero.")
        if value > left:
            raise RefundNotAllowedException(f"More than what can be refunded ({left}).")
        return value, []
    return left, []


def _give_back(order: Order, *, amount: Decimal, lines, reason: str, note: str, actor, method=None, payments=None) -> OrderRefund:
    """Write the refund and move the wallet money, commission and points it affects."""
    plan, left = [], amount
    for payment, open_amount in payments if payments is not None else _open_payments(order):
        part = min(open_amount, left)
        if part > 0:
            plan.append((payment, part))
            left -= part
    if left > 0:
        raise RefundNotAllowedException("More than what is left of the payments.")

    refund_id = uuid.uuid4()
    mistake = reason == RefundReason.ENTRY_MISTAKE
    before = order.refunded_amount
    wallet_tx = None
    if not mistake:
        from settlement.services import on_order_refunded as settle_refund
        from wallet.services import refund_order

        holder = settle_refund(order, amount=amount, refund_id=refund_id, actor=actor)
        wallet_part = sum((part for p, part in plan if p.method == PaymentMethod.WALLET), ZERO)
        if wallet_part > 0:
            wallet_tx = refund_order(order, actor=actor, amount=wallet_part, refund_id=refund_id, holder=holder)
            if wallet_tx is None:
                raise RefundNotAllowedException("The wallet payment of this order was already returned.")

    refund = OrderRefund.objects.create(
        id=refund_id, order=order, amount=amount, currency=order.currency, reason=reason,
        note=(note or "").strip()[:500], refunded_by=actor if getattr(actor, "pk", None) else None,
    )
    for payment, part in plan:
        wallet = payment.method == PaymentMethod.WALLET
        OrderRefundPart.objects.create(
            refund=refund, payment=payment, amount=part,
            method=payment.method if wallet or mistake or not method else method,
            wallet_transaction=wallet_tx if wallet else None,
        )
    for line, quantity, worth in lines:
        OrderRefundLine.objects.create(refund=refund, order_item=line, quantity=quantity, amount=worth)
    sync(order)
    if not mistake:
        _rewards(order, before=before, refund=refund)
        _refresh_stats(order)
    return refund


def _rewards(order: Order, *, before: Decimal, refund: OrderRefund) -> None:
    from loyalty.services import on_order_partly_refunded, on_order_refunded
    from referrals.services import on_order_partly_refunded as referral_partly
    from referrals.services import on_order_refunded as referral_refunded

    if order.payment_status == PaymentStatus.REFUNDED:
        referral_refunded(order)
        if not before:
            on_order_refunded(order)
            return
    else:
        referral_partly(order, remaining=order.total - order.refunded_amount)
    # Points were given for what was left to pay for when the order was done.
    settled = getattr(order, "settlement", None)
    base = settled.gross if settled is not None else order.total
    if base <= 0:
        return
    at_done = order.total - base
    share = lambda value: min(max((value - at_done) / base, ZERO), Decimal("1"))  # noqa: E731
    on_order_partly_refunded(
        order, before=share(before), after=share(order.refunded_amount), refund_id=refund.id
    )


def _refresh_stats(order: Order) -> None:
    """The saved daily totals of an older day change with it."""
    from analytics import stats

    if order.created_at > timezone.now() - timedelta(days=stats.LIVE_DAYS - 1):
        return

    def run():
        try:
            from analytics.tasks import refresh_order_day

            refresh_order_day.delay(str(order.id))
        except Exception:  # noqa: BLE001 — the nightly count catches up
            logger.exception("Could not refresh the statistics of order %s", order.id)

    transaction.on_commit(run)


def refund_cancelled(order: Order, *, actor=None, methods=(PaymentMethod.WALLET,)) -> None:
    """The order was just cancelled: give back what was paid with ``methods``.
    For a member of staff take them from ``methods_to_refund``."""
    from loyalty.services import on_order_refunded
    from referrals.services import on_order_refunded as referral_refunded

    ensure_recorded(order)
    open_payments = [
        (p, left) for p, left in _open_payments(order) if p.method in methods
    ] if refundable(order) > 0 else []
    if open_payments:
        _give_back(
            order, amount=sum((left for _, left in open_payments), ZERO), lines=[], reason=RefundReason.CANCELLED,
            note="", actor=actor, payments=open_payments,
        )
    # Anything earned is undone whether or not the money is back yet.
    on_order_refunded(order)
    referral_refunded(order)


# ── Staff actions (console) ──────────────────────────────────────────────────


def may_refund(user, branch) -> bool:
    from access.authorization.console_workspace import user_has_console_permissions

    return user_has_console_permissions(
        user=user, tenant_id=branch.tenant_id, branch_id=branch.id, permission_slugs=("payments.refund",)
    )


def methods_to_refund(user, branch) -> tuple:
    """What a member of staff who cancels an order gives back with it."""
    return (PaymentMethod.WALLET, *IN_PERSON) if user is not None and may_refund(user, branch) else ()


def _locked(order_id) -> Order:
    from orders.selectors import OrdersDataAccessLayer

    order = OrdersDataAccessLayer().get_order_by_public_id_for_update(order_id)
    if order is None:
        raise NotFound("Order not found.")
    return order


def _announce(order: Order) -> None:
    from orders.ws.notifications import notify_order_status_change, schedule_console_order_changed

    schedule_console_order_changed(order)
    transaction.on_commit(lambda: notify_order_status_change(order))


def take_payments(*, user, order_id, rows: list[dict]) -> Order:
    from access.authorization.console_workspace import user_has_console_permissions
    from orders.selectors import OrdersDataAccessLayer

    with transaction.atomic():
        order = _locked(order_id)
        if not user_has_console_permissions(
            user=user, tenant_id=order.branch.tenant_id, branch_id=order.branch_id, permission_slugs=("payments.process",)
        ):
            raise PermissionDenied("You cannot take payments.")
        record_payments(order, rows, actor=user)
        _announce(order)
    return OrdersDataAccessLayer().get_order_by_id(order.id)


def _check_may_refund(user, order: Order) -> None:
    if not may_refund(user, order.branch):
        raise PermissionDenied("You cannot give refunds.")


def preview_refund(*, user, order_id, reason: str, items=None, amount=None) -> Decimal:
    with transaction.atomic():
        order = _locked(order_id)
        _check_may_refund(user, order)
        ensure_recorded(order)
        return _plan(order, reason=reason, items=items, amount=amount)[0]


def refund(*, user, order_id, reason: str, note: str = "", items=None, amount=None, method=None) -> Order:
    from orders.selectors import OrdersDataAccessLayer

    with transaction.atomic():
        order = _locked(order_id)
        _check_may_refund(user, order)
        ensure_recorded(order)
        total, lines = _plan(order, reason=reason, items=items, amount=amount)
        _give_back(order, amount=total, lines=lines, reason=reason, note=note, actor=user, method=method)
        _announce(order)
    return OrdersDataAccessLayer().get_order_by_id(order.id)
