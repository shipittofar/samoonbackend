"""One function per business event; called from the services that own the
event. Each decides who is told and with what details, then hands off to
services.notify (which waits for the transaction to commit)."""
from __future__ import annotations

import logging

from django.utils import timezone

from notifications.services import notify, platform_superusers, tenant_staff_with

logger = logging.getLogger(__name__)

ORDER_STAFF_PERMISSIONS = ("orders.view", "orders.manage")
RESERVATION_STAFF_PERMISSIONS = ("reservations.view", "reservations.manage")
REVIEW_STAFF_PERMISSIONS = ("reviews.view", "reviews.manage")
LOW_RATING = 2


def _safe(fn):
    """Events never raise into the caller."""

    def wrapper(*args, **kwargs):
        try:
            fn(*args, **kwargs)
        except Exception:
            logger.exception("Notification event %s failed", fn.__name__)

    wrapper.__name__ = fn.__name__
    return wrapper


def _person(user, fallback: str = "") -> str:
    if user is None:
        return fallback
    full = " ".join(p for p in (user.first_name, user.last_name) if p)
    return full or fallback or (user.phone_number or "")


def _when(dt, branch=None) -> str:
    if not dt:
        return ""
    # The branch's local time, not the server's UTC.
    from reservations.services.slots import branch_zone

    return timezone.localtime(dt, branch_zone(branch)).strftime("%Y-%m-%d %H:%M")


# ── Orders ───────────────────────────────────────────────────────────────────


def _order_data(order) -> dict:
    return {
        "order_id": str(order.id),
        "order_number": order.order_number,
        "branch": order.branch.name,
        "customer": _person(getattr(order, "customer", None), "—"),
        "status": order.status,
    }


@_safe
def order_created(order) -> None:
    tenant = order.branch.tenant
    notify(
        recipients=tenant_staff_with(tenant, ORDER_STAFF_PERMISSIONS, branch=order.branch),
        type_="order_created",
        tenant=tenant,
        branch=order.branch,
        actor=getattr(order, "customer", None),
        data=_order_data(order),
        link_id=order.id,
        link_href=f"/console/orders/{order.id}",
    )


@_safe
def order_status_changed(order, *, actor=None) -> None:
    """Tell the customer; a cancellation by the customer goes to the staff."""
    customer = getattr(order, "customer", None)
    if actor is not None and customer is not None and actor.id == customer.id:
        tenant = order.branch.tenant
        notify(
            recipients=tenant_staff_with(tenant, ORDER_STAFF_PERMISSIONS, branch=order.branch),
            type_="order_cancelled_by_customer",
            tenant=tenant,
            branch=order.branch,
            actor=actor,
            data=_order_data(order),
            link_id=order.id,
            link_href=f"/console/orders/{order.id}",
        )
        return
    if customer is None:
        return
    if order.status == "ready" and _route_order_ready(order, customer, actor):
        return
    notify(
        recipients=[customer],
        type_="order_status_changed",
        tenant=None,
        actor=actor,
        data={**_order_data(order), "tenant_id": str(order.branch.tenant_id)},
        link_id=order.id,
        link_href=f"/order/{order.id}/track",
    )


@_safe
def order_pending_warning(order, *, minutes: int) -> None:
    """Staff: this order has been waiting ``minutes`` for someone to accept it."""
    tenant = order.branch.tenant
    notify(
        recipients=tenant_staff_with(tenant, ORDER_STAFF_PERMISSIONS, branch=order.branch),
        type_="order_pending_warning",
        tenant=tenant,
        branch=order.branch,
        data={**_order_data(order), "minutes": minutes},
        link_id=order.id,
        link_href=f"/console/orders/{order.id}",
    )


@_safe
def order_auto_cancelled(order, *, minutes: int) -> None:
    """Nobody accepted the order in time: tell the staff and the customer."""
    tenant = order.branch.tenant
    data = {**_order_data(order), "minutes": minutes}
    notify(
        recipients=tenant_staff_with(tenant, ORDER_STAFF_PERMISSIONS, branch=order.branch),
        type_="order_auto_cancelled",
        tenant=tenant,
        branch=order.branch,
        data=data,
        link_id=order.id,
        link_href=f"/console/orders/{order.id}",
    )
    customer = getattr(order, "customer", None)
    if customer is not None:
        notify(
            recipients=[customer],
            type_="order_auto_cancelled_customer",
            data={**data, "tenant_id": str(order.branch.tenant_id)},
            link_id=order.id,
            link_href=f"/order/{order.id}/track",
        )


# ── Reservations ─────────────────────────────────────────────────────────────


def _reservation_data(reservation) -> dict:
    return {
        "reservation_id": str(reservation.id),
        "branch": reservation.branch.name,
        "customer": reservation.guest_name or _person(getattr(reservation, "customer", None), "—"),
        "party_size": reservation.party_size,
        "when": _when(reservation.reserved_at, reservation.branch),
        "status": reservation.status,
    }


@_safe
def reservation_created(reservation) -> None:
    tenant = reservation.branch.tenant
    notify(
        recipients=tenant_staff_with(tenant, RESERVATION_STAFF_PERMISSIONS, branch=reservation.branch),
        type_="reservation_created",
        tenant=tenant,
        branch=reservation.branch,
        actor=getattr(reservation, "customer", None),
        data=_reservation_data(reservation),
        link_id=reservation.id,
        link_href=f"/console/reservations/{reservation.id}",
    )


@_safe
def reservation_status_changed(reservation, *, actor=None) -> None:
    customer = getattr(reservation, "customer", None)
    if actor is not None and customer is not None and actor.id == customer.id:
        tenant = reservation.branch.tenant
        notify(
            recipients=tenant_staff_with(tenant, RESERVATION_STAFF_PERMISSIONS, branch=reservation.branch),
            type_="reservation_cancelled_by_customer",
            tenant=tenant,
            branch=reservation.branch,
            actor=actor,
            data=_reservation_data(reservation),
            link_id=reservation.id,
            link_href=f"/console/reservations/{reservation.id}",
        )
        return
    type_ = {"confirmed": "reservation_confirmed", "cancelled": "reservation_cancelled"}.get(reservation.status)
    if customer is None or type_ is None:
        return
    notify(
        recipients=[customer],
        type_=type_,
        actor=actor,
        data=_reservation_data(reservation),
        link_id=reservation.id,
        link_href="/dashboard/reservations",
    )


def _waitlist_data(entry) -> dict:
    return {
        "entry_id": str(entry.id),
        "branch": entry.branch.name,
        "customer": entry.guest_name or _person(getattr(entry, "customer", None), "—"),
        "party_size": entry.party_size,
        "when": _when(entry.wanted_at, entry.branch),
    }


@_safe
def waitlist_joined(entry) -> None:
    tenant = entry.branch.tenant
    notify(
        recipients=tenant_staff_with(tenant, RESERVATION_STAFF_PERMISSIONS, branch=entry.branch),
        type_="waitlist_joined",
        tenant=tenant,
        branch=entry.branch,
        actor=entry.customer,
        data=_waitlist_data(entry),
        link_id=entry.id,
        link_href="/console/reservations/live",
    )


@_safe
def waitlist_called(entry, *, actor=None) -> None:
    if entry.customer is None:
        return
    code = entry.called_table.code if entry.called_table_id else ""
    notify(
        recipients=[entry.customer],
        type_="waitlist_called",
        actor=actor,
        # The table's code in the message, each language its own way.
        data={**_waitlist_data(entry), "table": code, "table_part": f" ({code})" if code else ""},
        link_id=entry.id,
        link_href="/dashboard/reservations",
    )


@_safe
def waitlist_booked(entry, *, actor=None) -> None:
    if entry.customer is None or entry.reservation is None:
        return
    notify(
        recipients=[entry.customer],
        type_="waitlist_booked",
        actor=actor,
        data={**_waitlist_data(entry), "reservation_id": str(entry.reservation_id)},
        link_id=entry.reservation_id,
        link_href="/dashboard/reservations",
    )


@_safe
def reservation_moved_by_customer(reservation, *, previous) -> None:
    tenant = reservation.branch.tenant
    notify(
        recipients=tenant_staff_with(tenant, RESERVATION_STAFF_PERMISSIONS, branch=reservation.branch),
        type_="reservation_moved_by_customer",
        tenant=tenant,
        branch=reservation.branch,
        actor=getattr(reservation, "customer", None),
        data={**_reservation_data(reservation), "previous": _when(previous, reservation.branch)},
        link_id=reservation.id,
        link_href=f"/console/reservations/{reservation.id}",
    )


@_safe
def reservation_changed_by_customer(reservation, *, previous) -> None:
    """The customer changed the party size or table (and maybe the time)."""
    tenant = reservation.branch.tenant
    notify(
        recipients=tenant_staff_with(tenant, RESERVATION_STAFF_PERMISSIONS, branch=reservation.branch),
        type_="reservation_changed_by_customer",
        tenant=tenant,
        branch=reservation.branch,
        actor=getattr(reservation, "customer", None),
        data={
            **_reservation_data(reservation),
            "previous": _when(previous, reservation.branch),
            "tables": ", ".join(sorted(t.code for t in reservation.tables.all())),
        },
        link_id=reservation.id,
        link_href=f"/console/reservations/{reservation.id}",
    )


@_safe
def reservation_reminder(reservation) -> None:
    customer = getattr(reservation, "customer", None)
    if customer is None:
        return
    notify(
        recipients=[customer],
        type_="reservation_reminder",
        data=_reservation_data(reservation),
        link_id=reservation.id,
        link_href="/dashboard/reservations",
    )


@_safe
def reservation_duration_changed(reservation, *, actor=None) -> None:
    customer = getattr(reservation, "customer", None)
    if customer is None:
        return
    notify(
        recipients=[customer],
        type_="reservation_duration_changed",
        actor=actor,
        data={**_reservation_data(reservation), "until": _when(reservation.ends_at, reservation.branch)[-5:]},
        link_id=reservation.id,
        link_href="/dashboard/reservations",
    )


# ── Appointments (salon, clinic) ─────────────────────────────────────────────


def _appointment_data(row) -> dict:
    return {
        "appointment_id": str(row.id),
        "branch": row.branch.name,
        "customer": row.guest_name or _person(getattr(row, "customer", None), "—"),
        "service": row.service_name,
        "provider": row.provider.name if row.provider_id else "",
        "when": _when(row.starts_at, row.branch),
        "status": row.status,
    }


def _appointment_staff(row):
    tenant = row.branch.tenant
    return tenant, tenant_staff_with(tenant, RESERVATION_STAFF_PERMISSIONS, branch=row.branch)


@_safe
def appointment_created(row) -> None:
    tenant, staff = _appointment_staff(row)
    notify(
        recipients=staff,
        type_="appointment_created",
        tenant=tenant,
        branch=row.branch,
        actor=getattr(row, "customer", None),
        data=_appointment_data(row),
        link_id=row.id,
        link_href=f"/console/appointments?id={row.id}",
    )


@_safe
def appointment_status_changed(row, *, actor=None) -> None:
    customer = getattr(row, "customer", None)
    if actor is not None and customer is not None and actor.id == customer.id:
        tenant, staff = _appointment_staff(row)
        notify(
            recipients=staff,
            type_="appointment_cancelled_by_customer",
            tenant=tenant,
            branch=row.branch,
            actor=actor,
            data=_appointment_data(row),
            link_id=row.id,
            link_href=f"/console/appointments?id={row.id}",
        )
        return
    type_ = {"confirmed": "appointment_confirmed", "cancelled": "appointment_cancelled"}.get(row.status)
    if customer is None or type_ is None:
        return
    notify(
        recipients=[customer],
        type_=type_,
        actor=actor,
        data=_appointment_data(row),
        link_id=row.id,
        link_href="/dashboard/appointments",
    )


@_safe
def appointment_moved_by_customer(row, *, previous) -> None:
    tenant, staff = _appointment_staff(row)
    notify(
        recipients=staff,
        type_="appointment_moved_by_customer",
        tenant=tenant,
        branch=row.branch,
        actor=getattr(row, "customer", None),
        data={**_appointment_data(row), "previous": _when(previous, row.branch)},
        link_id=row.id,
        link_href=f"/console/appointments?id={row.id}",
    )


@_safe
def appointment_reminder(row) -> None:
    customer = getattr(row, "customer", None)
    if customer is None:
        return
    notify(
        recipients=[customer],
        type_="appointment_reminder",
        data=_appointment_data(row),
        link_id=row.id,
        link_href="/dashboard/appointments",
    )


# ── Loyalty ──────────────────────────────────────────────────────────────────


@_safe
def loyalty_points_earned(account, tx) -> None:
    notify(
        recipients=[account.user],
        type_="loyalty_points_earned",
        data={"business": account.tenant.name, "points": tx.points, "balance": account.points, "what": tx.description},
        link_id=account.tenant_id,
        link_href="/dashboard/loyalty",
    )


@_safe
def loyalty_points_expired(account, points: int) -> None:
    notify(
        recipients=[account.user],
        type_="loyalty_points_expired",
        data={"business": account.tenant.name, "points": points},
        link_id=account.tenant_id,
        link_href="/dashboard/loyalty",
    )


# ── Referrals ────────────────────────────────────────────────────────────────


@_safe
def referral_joined(referral) -> None:
    """Tell the inviter that a friend joined with their code."""
    notify(
        recipients=[referral.referrer],
        type_="referral_joined",
        data={"friend": (referral.referee.first_name or "").strip() or "—"},
        link_id=referral.id,
        link_href="/dashboard/referrals",
    )


@_safe
def referral_rewarded(referral) -> None:
    for user, amount, type_ in (
        (referral.referrer, referral.referrer_amount, "referral_rewarded"),
        (referral.referee, referral.referee_amount, "referral_welcome_rewarded"),
    ):
        if not amount or amount <= 0:
            continue
        notify(
            recipients=[user],
            type_=type_,
            data={
                "amount": _money(amount),
                "currency": referral.currency,
                "friend": (referral.referee.first_name or "").strip() or "—",
            },
            link_id=referral.id,
            link_href="/dashboard/referrals",
        )


# ── Day route (only while the customer is on it) ─────────────────────────────


def _route_link(stop, param: str = "stop") -> str:
    return f"/plan?{param}={stop.task_id}"


def _route_order_ready(order, customer, actor) -> bool:
    """An order made from the customer's route: one route alert that opens
    the stop, instead of the usual order update. False when it is not on it."""
    from day_route.services import route_stop_for_order
    from notifications.services import wants

    try:
        stop = route_stop_for_order(order)
    except Exception:
        logger.exception("Day route lookup failed for order %s", order.id)
        return False
    # Route alerts turned off: the usual order update still comes.
    if stop is None or not wants(customer.id, tenant_id=None, category="route", priority="high"):
        return False
    notify(
        recipients=[customer],
        type_="route_order_ready",
        actor=actor,
        data={**_order_data(order), "tenant_id": str(order.branch.tenant_id), "task_id": stop.task_id},
        link_id=order.id,
        link_href=_route_link(stop),
    )
    return True


@_safe
def route_time_to_go(stop) -> None:
    from day_route.services import clock

    route = stop.route
    notify(
        recipients=[route.user],
        type_="route_time_to_go",
        data={
            "place": stop.place,
            "leave": clock(stop.leave_at, route.tz),
            "arrive": clock(stop.arrive_at, route.tz),
            "task_id": stop.task_id,
        },
        link_id=stop.task_id,
        link_href=_route_link(stop),
    )


@_safe
def route_running_late(stop, *, kind: str, at, booking) -> None:
    from day_route.services import clock

    route = stop.route
    data = {
        "place": stop.place,
        "branch": booking.branch.name,
        "time": clock(at, route.tz),
        "task_id": stop.task_id,
        "booking_id": str(booking.id),
    }
    if kind == "appointment":
        data["service"] = booking.service_name
    notify(
        recipients=[route.user],
        type_="route_late_appointment" if kind == "appointment" else "route_late_table",
        data=data,
        link_id=booking.id,
        link_href=_route_link(stop, "move"),
    )


# ── Business registration ────────────────────────────────────────────────────


@_safe
def business_request_created(item) -> None:
    notify(
        recipients=platform_superusers(),
        type_="business_request_created",
        actor=item.user,
        data={"request_id": str(item.id), "business": item.name, "applicant": _person(item.user, "—")},
        link_id=item.id,
        link_href="/console/platform/requests",
    )


@_safe
def business_request_decided(item, *, actor=None) -> None:
    approved = item.status == "approved"
    tenant = getattr(item, "tenant", None) if approved else None
    notify(
        recipients=[item.user],
        type_="business_request_approved" if approved else "business_request_rejected",
        tenant=None,
        actor=actor,
        data={
            "request_id": str(item.id),
            "business": item.name,
            "reason": getattr(item, "rejection_reason", "") or "",
            **({"tenant_id": str(tenant.id)} if tenant else {}),
        },
        link_id=getattr(tenant, "id", "") or item.id,
        link_href="/console" if approved else "/business/register",
    )


# ── Staff ────────────────────────────────────────────────────────────────────


_STAFF_MEMBER_LINKS = {
    "staff_created": "/console",
    # The invited person answers from their own account, not the console.
    "staff_invited": "/dashboard/invitations",
}


@_safe
def staff_membership_changed(membership, type_: str, *, actor=None) -> None:
    """To the staff member. type_: staff_invited | staff_invite_cancelled |
    staff_created | staff_suspended | staff_removed."""
    tenant = membership.tenant
    notify(
        recipients=[membership.user],
        type_=type_,
        tenant=tenant if type_ == "staff_created" else None,
        actor=actor,
        data={"business": tenant.name, "tenant_id": str(tenant.id)},
        link_id=tenant.id,
        link_href=_STAFF_MEMBER_LINKS.get(type_, ""),
    )


@_safe
def staff_invitation_answered(membership, type_: str) -> None:
    """To whoever sent the invitation. type_: staff_invite_accepted | staff_invite_declined."""
    if not membership.invited_by_id:
        return
    tenant = membership.tenant
    person = membership.user
    name = " ".join(p for p in (person.first_name, person.last_name) if p) or (
        person.email or person.phone_number or ""
    )
    notify(
        recipients=[membership.invited_by],
        type_=type_,
        tenant=tenant,
        actor=person,
        data={"business": tenant.name, "tenant_id": str(tenant.id), "name": name},
        link_id=tenant.id,
        link_href="/console/staff",
    )


# ── Account security ─────────────────────────────────────────────────────────


@_safe
def password_changed(user) -> None:
    notify(recipients=[user], type_="password_changed", actor=user, data={})


@_safe
def wallet_health_problem(report: dict) -> None:
    """Superusers: the daily ledger check found problems."""
    problems = report.get("problems") or []
    if not problems:
        return
    notify(
        recipients=platform_superusers(),
        type_="wallet_health_problem",
        data={"count": len(problems), "first": str(problems[0])[:200]},
        link_href="/console/platform/wallets",
    )


@_safe
def server_alert(type_: str, data: dict) -> None:
    """Superusers: a server problem started, or is over (monitoring.alerts)."""
    notify(
        recipients=platform_superusers(), type_=type_, data=data, link_href="/console/platform/monitoring",
    )


# ── Wallet ───────────────────────────────────────────────────────────────────


def _money(value) -> str:
    """1234.5000 -> "1,234.5"; 200000.0000 -> "200,000"."""
    from decimal import Decimal

    d = Decimal(value).normalize()
    text = f"{d:,f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


@_safe
def wallet_transaction(tx) -> None:
    """Tell the customer whose wallet a ledger transaction touched."""
    type_ = {
        "order_payment": "wallet_payment",
        "order_refund": "wallet_refund",
        "topup": "wallet_topup",
        "adjustment": "wallet_adjustment",
    }.get(tx.kind)
    if type_ is None:
        return
    for entry in tx.entries.select_related("account__user"):
        account = entry.account
        if account.kind != "customer" or account.user is None:
            continue
        order = tx.order
        notify(
            recipients=[account.user],
            type_=type_,
            actor=tx.created_by if tx.created_by_id != account.user_id else None,
            data={
                "amount": _money(abs(entry.amount)),
                "signed_amount": ("+" if entry.amount > 0 else "−") + _money(abs(entry.amount)),
                "currency": tx.currency,
                "balance": _money(entry.balance_after),
                "reason": tx.description if tx.kind == "adjustment" else "",
                "order_number": getattr(order, "order_number", "") or "",
                "transaction_id": str(tx.id),
            },
            link_id=getattr(order, "id", "") or tx.id,
            link_href=f"/order/{order.id}/track" if order else "/dashboard/wallet",
        )


# ── Reviews ──────────────────────────────────────────────────────────────────


def _excerpt(text: str, limit: int = 80) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


@_safe
def review_created(review) -> None:
    """Staff who see reviews: a customer reviewed the business (1–2 stars raised)."""
    tenant = review.tenant
    place = review.branch.name if review.branch_id else tenant.name
    if review.menu_item_id:
        place = f"{review.menu_item.name} ({place})"
    notify(
        recipients=tenant_staff_with(tenant, REVIEW_STAFF_PERMISSIONS, branch=review.branch),
        type_="review_low_rating" if review.rating <= LOW_RATING else "review_created",
        tenant=tenant,
        branch=review.branch,
        actor=review.customer,
        data={
            "review_id": str(review.id),
            "customer": _person(review.customer, "—"),
            "place": place,
            "rating": review.rating,
            "excerpt": _excerpt(review.comment) or "—",
        },
        link_id=review.id,
        link_href="/console/reviews",
    )


@_safe
def review_replied(review) -> None:
    """The customer: the business answered their review."""
    tenant = review.tenant
    notify(
        recipients=[review.customer],
        type_="review_replied",
        tenant=None,
        data={
            "review_id": str(review.id),
            "tenant_id": str(tenant.id),
            "business": tenant.name,
            "excerpt": _excerpt(review.reply_text),
        },
        link_id=review.id,
        link_href=f"/{tenant.slug}" if tenant.slug else "",
    )
