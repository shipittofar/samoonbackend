"""Referrals: codes, joining, qualifying, paying, reversing, fraud checks
and the superuser's decisions (see referrals/models.py).

Rules of thumb:
- Nothing here may break a signup, an order or an appointment (``_safely``).
- Only the server decides that a referral qualifies; the browser can't.
- Money moves only through ``wallet.services.post`` with one idempotency key
  per side, so paying twice is impossible.
"""
from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from referrals.models import (
    COUNTED_STATUSES,
    OPEN_STATUSES,
    Referral,
    ReferralCode,
    ReferralEvent,
    ReferralProgram,
    ReferralSource,
    ReferralStatus,
    new_code,
)

logger = logging.getLogger(__name__)

SETTINGS_KEY = "referrals.program"

# Flags (shown to superusers; any of them sends the referral to review when
# the program says so).
FLAG_SAME_IP = "ip_repeat"            # several friends joined from one address in a day
FLAG_SAME_DEVICE = "device_repeat"    # the device was already used by another referral
FLAG_RETURNING = "returning_account"  # the phone/email belonged to a deleted account
FLAG_REFERRER_LIMIT = "referrer_limit"  # the referrer reached a limit: only the friend is paid
FLAG_BUDGET = "budget"                # the program's budget would run out
FLAG_SAME_PAYER = "same_contact"      # friend and referrer share a phone or email part
REVIEW_FLAGS = {FLAG_SAME_IP, FLAG_SAME_DEVICE, FLAG_RETURNING, FLAG_SAME_PAYER, FLAG_BUDGET}


def _safely(fn, *args, **kwargs):
    try:
        with transaction.atomic():
            return fn(*args, **kwargs)
    except Exception:
        logger.exception("Referral %s failed", fn.__name__)
        return None


def client_ip(request) -> str | None:
    """The caller's address as the throttles see it (honours NUM_PROXIES)."""
    from ipaddress import ip_address

    from rest_framework.settings import api_settings

    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    raw = request.META.get("REMOTE_ADDR") or ""
    proxies = api_settings.NUM_PROXIES
    if proxies is not None and xff:
        addrs = [a.strip() for a in xff.split(",") if a.strip()]
        if proxies > 0 and addrs:
            raw = addrs[-min(proxies, len(addrs))]
    try:
        return str(ip_address(raw))
    except ValueError:
        return None


def _event(referral: Referral, action: str, *, note: str = "", actor=None) -> None:
    ReferralEvent.objects.create(
        referral=referral, action=action, note=(note or "")[:300],
        actor=actor if getattr(actor, "pk", None) else None,
    )


def _dec(value) -> Decimal:
    try:
        return Decimal(str(value if value not in (None, "") else "0"))
    except (InvalidOperation, TypeError):
        return Decimal("0")


# ── Programs ─────────────────────────────────────────────────────────────────


def _running(qs, now=None):
    now = now or timezone.now()
    return qs.filter(active=True).filter(Q(starts_at__isnull=True) | Q(starts_at__lte=now)).filter(
        Q(ends_at__isnull=True) | Q(ends_at__gt=now)
    )


def current_program(code: ReferralCode | None = None) -> ReferralProgram | None:
    """The rules a new referral joins: the code's personal program, else a
    running campaign, else the default program (if it is on)."""
    now = timezone.now()
    if code is not None and code.program_id:
        personal = _running(ReferralProgram.objects.filter(pk=code.program_id), now).first()
        if personal is not None:
            return personal
    campaign = _running(ReferralProgram.objects.filter(is_default=False, is_personal=False), now).order_by("-created_at").first()
    if campaign is not None:
        return campaign
    return _running(ReferralProgram.objects.filter(is_default=True), now).first()


def default_program() -> ReferralProgram:
    """The default program, made (off) on first use so superusers can edit it."""
    row = ReferralProgram.objects.filter(is_default=True).first()
    if row is None:
        try:
            with transaction.atomic():
                row = ReferralProgram.objects.create(
                    name="Default", is_default=True, active=False,
                    referrer_reward=Decimal("100000"), referee_reward=Decimal("100000"),
                    min_order_amount=Decimal("300000"),
                )
        except IntegrityError:
            row = ReferralProgram.objects.get(is_default=True)
    return row


def program_spent(program: ReferralProgram) -> dict:
    """Money paid and promised (qualified, waiting for review) by a program."""
    def total(statuses):
        row = Referral.objects.filter(program=program, status__in=statuses).aggregate(
            a=Sum("referrer_amount"), b=Sum("referee_amount")
        )
        return (row["a"] or Decimal("0")) + (row["b"] or Decimal("0"))

    paid = total([ReferralStatus.REWARDED])
    promised = total([ReferralStatus.QUALIFIED, ReferralStatus.REVIEW])
    return {"paid": paid, "promised": promised}


# ── Codes ────────────────────────────────────────────────────────────────────


def normalize(code: str | None) -> str:
    return "".join(ch for ch in (code or "").upper() if ch.isalnum())[:20]


def code_for(user) -> ReferralCode:
    row = ReferralCode.objects.filter(user=user).first()
    if row is not None:
        return row
    for _ in range(10):
        try:
            with transaction.atomic():
                return ReferralCode.objects.create(user=user, code=new_code())
        except IntegrityError:
            row = ReferralCode.objects.filter(user=user).first()
            if row is not None:
                return row
    raise RuntimeError("Could not make a referral code.")


def set_code(row: ReferralCode, value: str) -> ReferralCode:
    """A superuser gives a code a custom value (letters and digits, 4–20)."""
    code = normalize(value)
    if not 4 <= len(code) <= 20:
        raise ValidationError({"code": "4 to 20 letters or digits."})
    if ReferralCode.objects.filter(code=code).exclude(pk=row.pk).exists():
        raise ValidationError({"code": "This code is taken."})
    row.code = code
    row.save(update_fields=["code", "updated_at"])
    return row


def find_code(value: str) -> ReferralCode | None:
    code = normalize(value)
    if not code:
        return None
    return (
        ReferralCode.objects.select_related("user", "program")
        .filter(code=code, active=True, user__is_active=True, user__is_deleted=False)
        .first()
    )


def preview(value: str) -> dict | None:
    """What a visitor sees for an invite link (no personal data but a first name)."""
    row = find_code(value)
    if row is None:
        return None
    program = current_program(row)
    if program is None:
        return None
    return {
        "code": row.code,
        "referrerName": (row.user.first_name or "").strip(),
        "program": public_program(program),
    }


def public_program(program: ReferralProgram) -> dict:
    return {
        "currency": program.currency,
        "referrerReward": str(program.referrer_reward),
        "refereeReward": str(program.referee_reward),
        "minOrderAmount": str(program.min_order_amount),
        "qualifyDays": program.qualify_days,
        "holdDays": program.hold_days,
        "attributionDays": program.attribution_days,
        "claimDays": program.claim_days,
        "countAppointments": program.count_appointments,
        "endsAt": program.ends_at.isoformat() if program.ends_at else None,
        "terms": program.terms or {},
    }


# ── Joining ──────────────────────────────────────────────────────────────────


def _digits(value: str | None) -> str:
    return "".join(ch for ch in (value or "") if ch.isdigit())


def _flags_for(referee, referrer, *, ip: str | None, device_id: str, program: ReferralProgram) -> list[str]:
    from accounts.models import User

    flags: list[str] = []
    day_ago = timezone.now() - timedelta(days=1)
    if ip:
        same_ip = Referral.objects.filter(signup_ip=ip, created_at__gte=day_ago).count()
        if same_ip + 1 > max(1, program.max_signups_per_ip_day):
            flags.append(FLAG_SAME_IP)
    if device_id and Referral.objects.filter(device_id=device_id).exists():
        flags.append(FLAG_SAME_DEVICE)
    deleted = Q()
    if referee.phone_number:
        deleted |= Q(deleted_phone_number=referee.phone_number)
    if referee.email:
        deleted |= Q(deleted_email__iexact=referee.email)
    people = getattr(User, "all_objects", User.objects)  # deleted accounts too
    if deleted and people.filter(deleted).exclude(pk=referee.pk).exists():
        flags.append(FLAG_RETURNING)
    a, b = _digits(referee.phone_number), _digits(referrer.phone_number)
    if (a and b and a[-8:] == b[-8:]) or (
        referee.email and referrer.email and referee.email.split("@")[0].lower() == referrer.email.split("@")[0].lower()
    ):
        flags.append(FLAG_SAME_PAYER)
    return flags


def _has_done_order(user) -> bool:
    from orders.models import Order, OrderStatus

    done = (OrderStatus.SERVED, OrderStatus.DELIVERED, OrderStatus.PICKED_UP, OrderStatus.COMPLETED)
    if Order.objects.filter(customer=user, status__in=done).exists():
        return True
    from appointments.models import Appointment, AppointmentStatus

    return Appointment.objects.filter(customer=user, status=AppointmentStatus.COMPLETED).exists()


def attach(referee, code: str, *, source: str = ReferralSource.CODE, ip: str | None = None,
           device_id: str = "", actor=None) -> Referral:
    """Link a new account to whoever invited it. Raises ValidationError with a
    ``code`` field when it can't (bad code, own code, already invited…)."""
    row = find_code(code)
    if row is None:
        raise ValidationError({"code": "This invite code is not valid."}, code="invalid_code")
    if row.user_id == referee.pk:
        raise ValidationError({"code": "You can't use your own code."}, code="own_code")
    if Referral.objects.filter(referee=referee).exists():
        raise ValidationError({"code": "You already joined with an invite."}, code="already_referred")
    if Referral.objects.filter(referrer=referee, referee=row.user).exists():
        raise ValidationError({"code": "You invited this person."}, code="circular")
    program = current_program(row)
    if program is None:
        raise ValidationError({"code": "Invites are paused right now."}, code="program_off")

    flags = _flags_for(referee, row.user, ip=ip, device_id=device_id, program=program)
    start = timezone.now()
    try:
        with transaction.atomic():
            referral = Referral.objects.create(
                referrer=row.user, referee=referee, code=row.code, program=program, rules=program.snapshot(),
                source=source, signup_ip=ip or None, device_id=(device_id or "")[:64], flags=flags,
                qualify_deadline=start + timedelta(days=program.qualify_days), currency=program.currency,
            )
            _event(referral, "joined", note=", ".join(flags), actor=actor)
    except IntegrityError:
        raise ValidationError({"code": "You already joined with an invite."}, code="already_referred")
    transaction.on_commit(lambda: _notify("referral_joined", referral))
    return referral


def attach_at_signup(referee, code: str, *, from_link: bool, ip: str | None, device_id: str) -> Referral | None:
    """Called by register: a bad code never stops the signup."""
    if not normalize(code):
        return None
    try:
        with transaction.atomic():
            return attach(
                referee, code, source=ReferralSource.LINK if from_link else ReferralSource.CODE,
                ip=ip, device_id=device_id,
            )
    except ValidationError:
        return None
    except Exception:
        logger.exception("Referral at signup failed")
        return None


def claim(referee, code: str, *, ip: str | None, device_id: str) -> Referral:
    """A friend who forgot the code types it shortly after signup, before any order."""
    row = find_code(code)
    if row is None:
        raise ValidationError({"code": "This invite code is not valid."}, code="invalid_code")
    program = current_program(row)
    if program is None:
        raise ValidationError({"code": "Invites are paused right now."}, code="program_off")
    days = program.claim_days
    if referee.created_at < timezone.now() - timedelta(days=days):
        raise ValidationError({"code": "It is too late to add an invite code."}, code="claim_closed")
    if _has_done_order(referee):
        raise ValidationError({"code": "Invite codes can only be added before your first order."}, code="claim_closed")
    return attach(referee, code, source=ReferralSource.CLAIM, ip=ip, device_id=device_id)


# ── Qualifying ───────────────────────────────────────────────────────────────


def _referrer_limit_reached(referral: Referral) -> bool:
    rules = referral.rules
    counted = Referral.objects.filter(referrer_id=referral.referrer_id, status__in=COUNTED_STATUSES).exclude(pk=referral.pk)
    counted = counted.filter(referrer_amount__gt=0)
    total_cap = rules.get("max_per_referrer_total")
    if total_cap and counted.count() >= int(total_cap):
        return True
    month_cap = rules.get("max_per_referrer_month")
    if month_cap:
        since = timezone.now() - timedelta(days=30)
        if counted.filter(qualified_at__gte=since).count() >= int(month_cap):
            return True
    return False


def _budget_left(referral: Referral) -> Decimal | None:
    program = referral.program
    if program is None or program.budget is None:
        return None
    spent = program_spent(program)
    return program.budget - spent["paid"] - spent["promised"]


def _qualify(user, *, amount, currency: str, order=None, appointment=None) -> Referral | None:
    if user is None:
        return None
    referral = Referral.objects.select_for_update().filter(referee=user, status=ReferralStatus.PENDING).first()
    if referral is None:
        return None
    rules = referral.rules
    now = timezone.now()
    if now > referral.qualify_deadline:
        return None  # the nightly job marks it expired
    if appointment is not None and not rules.get("count_appointments", True):
        return None
    from currencies.services import convert

    value = convert(_dec(amount), (currency or "IRT").upper(), referral.currency, use_step=False)
    if value is None or value < _dec(rules.get("min_order_amount")):
        return None

    flags = list(referral.flags or [])
    referrer_amount = _dec(rules.get("referrer_reward"))
    referee_amount = _dec(rules.get("referee_reward"))
    if referrer_amount > 0 and _referrer_limit_reached(referral):
        referrer_amount = Decimal("0")
        flags.append(FLAG_REFERRER_LIMIT)
    left = _budget_left(referral)
    if left is not None and referrer_amount + referee_amount > left:
        flags.append(FLAG_BUDGET)

    referral.order = order
    referral.appointment = appointment
    referral.order_amount = value
    referral.referrer_amount = referrer_amount
    referral.referee_amount = referee_amount
    referral.flags = sorted(set(flags))
    referral.qualified_at = now
    referral.release_at = now + timedelta(days=int(rules.get("hold_days") or 0))
    needs_review = rules.get("review_flagged", True) and bool(REVIEW_FLAGS & set(referral.flags))
    referral.status = ReferralStatus.REVIEW if needs_review else ReferralStatus.QUALIFIED
    referral.save()
    what = f"order {order.order_number}" if order is not None else f"appointment {getattr(appointment, 'id', '')}"
    _event(referral, "review" if needs_review else "qualified", note=what)
    if referral.status == ReferralStatus.QUALIFIED and referral.release_at <= now:
        _pay(referral)
    return referral


def on_order_done(order) -> Referral | None:
    return _safely(_qualify, order.customer, amount=order.total - order.refunded_amount, currency=order.currency or "IRT", order=order)


def on_appointment_done(appointment) -> Referral | None:
    return _safely(
        _qualify, appointment.customer, amount=appointment.price, currency=appointment.currency or "IRT",
        appointment=appointment,
    )


def _undo(referral: Referral, *, reason: str, actor=None) -> Referral:
    """The qualifying order was cancelled or refunded."""
    if referral.status in (ReferralStatus.QUALIFIED, ReferralStatus.REVIEW):
        reopen = timezone.now() <= referral.qualify_deadline
        referral.status = ReferralStatus.PENDING if reopen else ReferralStatus.EXPIRED
        referral.order = None
        referral.appointment = None
        referral.order_amount = None
        referral.referrer_amount = referral.referee_amount = Decimal("0")
        referral.qualified_at = referral.release_at = None
        referral.flags = [f for f in referral.flags if f not in (FLAG_REFERRER_LIMIT, FLAG_BUDGET)]
        referral.save()
        _event(referral, "reopened" if reopen else "expired", note=reason, actor=actor)
    elif referral.status == ReferralStatus.REWARDED:
        _claw_back(referral, reason=reason, actor=actor)
    return referral


def on_order_refunded(order) -> Referral | None:
    def run():
        referral = Referral.objects.select_for_update().filter(order=order).first()
        return _undo(referral, reason=f"Order {order.order_number} cancelled") if referral else None

    return _safely(run)


def on_order_partly_refunded(order, *, remaining: Decimal) -> Referral | None:
    """Part of the qualifying order was given back: it still counts while what
    is left reaches the program's smallest order."""
    def run():
        from currencies.services import convert

        referral = Referral.objects.select_for_update().filter(order=order).first()
        if referral is None:
            return None
        value = convert(_dec(remaining), (order.currency or "IRT").upper(), referral.currency, use_step=False)
        if value is not None and value > 0 and value >= _dec(referral.rules.get("min_order_amount")):
            return referral
        return _undo(referral, reason=f"Order {order.order_number} partly refunded")

    return _safely(run)


# ── Money ────────────────────────────────────────────────────────────────────


def _pay(referral: Referral, *, actor=None) -> Referral:
    from wallet.models import AccountKind, TransactionKind
    from wallet.services import Leg, customer_account, post, system_account

    currency = referral.currency
    pool = system_account(AccountKind.SYSTEM_REFERRAL, currency)
    for side, user, amount in (
        ("referee", referral.referee, referral.referee_amount),
        ("referrer", referral.referrer, referral.referrer_amount),
    ):
        if amount <= 0:
            continue
        account = customer_account(user, currency)
        tx = post(
            kind=TransactionKind.REFERRAL_REWARD, currency=currency,
            legs=[Leg(account, amount), Leg(pool, -amount)],
            idempotency_key=f"referral:{referral.id}:{side}",
            description="Referral reward" if side == "referrer" else "Welcome reward (invited)",
            created_by=actor, metadata={"referral": str(referral.id), "side": side},
        )
        setattr(referral, f"{side}_tx", tx)
    referral.status = ReferralStatus.REWARDED
    referral.rewarded_at = timezone.now()
    referral.save()
    _event(referral, "rewarded", actor=actor)
    transaction.on_commit(lambda: _notify("referral_rewarded", referral))
    return referral


def _claw_back(referral: Referral, *, reason: str, actor=None) -> Referral:
    """Take paid rewards back — only what is still in each wallet (never below zero)."""
    from wallet.models import AccountKind, TransactionKind, WalletAccount
    from wallet.services import Leg, customer_account, post, system_account

    pool = system_account(AccountKind.SYSTEM_REFERRAL, referral.currency)
    short = Decimal("0")
    for side, user in (("referee", referral.referee), ("referrer", referral.referrer)):
        paid = getattr(referral, f"{side}_tx")
        if paid is None:
            continue
        account = customer_account(user, referral.currency)
        balance = WalletAccount.objects.get(pk=account.pk).balance
        amount = getattr(referral, f"{side}_amount")
        back = min(amount, max(balance, Decimal("0")))
        short += amount - back
        if back > 0:
            post(
                kind=TransactionKind.REVERSAL, currency=referral.currency,
                legs=[Leg(account, -back), Leg(pool, back)],
                idempotency_key=f"referral:{referral.id}:{side}:reverse", reverses=paid,
                description=f"Referral reward taken back: {reason}"[:300], created_by=actor,
            )
    referral.status = ReferralStatus.REVERSED
    referral.reason = reason[:300]
    referral.save()
    note = reason if not short else f"{reason} (not taken back: {short} {referral.currency}, already spent)"
    _event(referral, "reversed", note=note, actor=actor)
    return referral


def release_due() -> dict:
    """Nightly + hourly: pay referrals whose hold is over; expire stale ones."""
    now = timezone.now()
    paid = failed = 0
    for pk in Referral.objects.filter(status=ReferralStatus.QUALIFIED, release_at__lte=now).values_list("pk", flat=True)[:500]:
        def run(pk=pk):
            referral = Referral.objects.select_for_update().get(pk=pk)
            if referral.status == ReferralStatus.QUALIFIED:
                _pay(referral)
                return True
            return False

        result = _safely(run)
        if result:
            paid += 1
        elif result is None:
            failed += 1
    expired = 0
    for referral in Referral.objects.filter(status=ReferralStatus.PENDING, qualify_deadline__lt=now)[:1000]:
        referral.status = ReferralStatus.EXPIRED
        referral.save(update_fields=["status", "updated_at"])
        _event(referral, "expired", note="No qualifying order in time")
        expired += 1
    return {"paid": paid, "failed": failed, "expired": expired}


# ── Superuser decisions ──────────────────────────────────────────────────────


def _need_reason(reason: str) -> str:
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError({"reason": "A reason is required."})
    return reason[:300]


def approve(referral_id, *, actor, reason: str = "", pay_now: bool = False) -> Referral:
    with transaction.atomic():
        referral = Referral.objects.select_for_update().get(pk=referral_id)
        if referral.status not in (ReferralStatus.REVIEW, ReferralStatus.QUALIFIED):
            raise ValidationError({"status": "Only referrals waiting for review or on hold can be approved."})
        if referral.status == ReferralStatus.REVIEW:
            referral.status = ReferralStatus.QUALIFIED
            referral.save(update_fields=["status", "updated_at"])
            _event(referral, "approved", note=reason, actor=actor)
        if pay_now or (referral.release_at and referral.release_at <= timezone.now()):
            _pay(referral, actor=actor)
        return referral


def reject(referral_id, *, actor, reason: str) -> Referral:
    reason = _need_reason(reason)
    with transaction.atomic():
        referral = Referral.objects.select_for_update().get(pk=referral_id)
        if referral.status not in OPEN_STATUSES:
            raise ValidationError({"status": "Only open referrals can be rejected."})
        referral.status = ReferralStatus.REJECTED
        referral.reason = reason
        referral.save(update_fields=["status", "reason", "updated_at"])
        _event(referral, "rejected", note=reason, actor=actor)
        return referral


def reverse(referral_id, *, actor, reason: str) -> Referral:
    reason = _need_reason(reason)
    with transaction.atomic():
        referral = Referral.objects.select_for_update().get(pk=referral_id)
        if referral.status != ReferralStatus.REWARDED:
            raise ValidationError({"status": "Only rewarded referrals can be reversed."})
        return _claw_back(referral, reason=reason, actor=actor)


def add_manually(*, referee, code: str, actor, reason: str) -> Referral:
    reason = _need_reason(reason)
    with transaction.atomic():
        referral = attach(referee, code, source=ReferralSource.ADMIN, actor=actor)
        _event(referral, "added", note=reason, actor=actor)
        return referral


# ── Program editing (superuser) ──────────────────────────────────────────────

INT_FIELDS = ("qualify_days", "hold_days", "attribution_days", "claim_days", "max_signups_per_ip_day")
OPTIONAL_INT_FIELDS = ("max_per_referrer_month", "max_per_referrer_total")
MONEY_FIELDS = ("referrer_reward", "referee_reward", "min_order_amount")
BOOL_FIELDS = ("active", "count_appointments", "review_flagged")


def _money(value, field: str, *, allow_null=False) -> Decimal | None:
    if value in (None, "") and allow_null:
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError):
        raise ValidationError({field: "Not a number."})
    if amount < 0 or amount > Decimal("1000000000000"):
        raise ValidationError({field: "Out of range."})
    return amount.quantize(Decimal("0.01"))


def _int(value, field: str, *, allow_null=False, low=0, high=3650) -> int | None:
    if value in (None, "") and allow_null:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValidationError({field: "Not a whole number."})
    if not low <= number <= high:
        raise ValidationError({field: f"Between {low} and {high}."})
    return number


def _when(value, field: str):
    if value in (None, ""):
        return None
    from django.utils.dateparse import parse_datetime

    parsed = parse_datetime(str(value))
    if parsed is None:
        raise ValidationError({field: "Not a date and time."})
    if timezone.is_naive(parsed):
        parsed = timezone.make_aware(parsed)
    return parsed


def save_program(program: ReferralProgram | None, data: dict, *, actor, reason: str = "") -> ReferralProgram:
    """Create or change a program from the panel; every change is logged."""
    from currencies.services import is_known
    from platform_settings.models import PlatformSettingChange

    creating = program is None
    program = program or ReferralProgram()
    before = None if creating else serialize_program(program, with_stats=False)

    if "name" in data or creating:
        name = str(data.get("name") or "").strip()[:120]
        if not name:
            raise ValidationError({"name": "A name is required."})
        program.name = name
    if "currency" in data:
        code = str(data.get("currency") or "").upper()
        if not is_known(code):
            raise ValidationError({"currency": "Unknown currency."})
        program.currency = code
    for field in MONEY_FIELDS:
        key = _camel(field)
        if key in data:
            setattr(program, field, _money(data[key], key))
    if "budget" in data:
        program.budget = _money(data["budget"], "budget", allow_null=True)
    for field in INT_FIELDS:
        key = _camel(field)
        if key in data:
            low = 1 if field in ("attribution_days", "qualify_days", "max_signups_per_ip_day") else 0
            setattr(program, field, _int(data[key], key, low=low))
    for field in OPTIONAL_INT_FIELDS:
        key = _camel(field)
        if key in data:
            setattr(program, field, _int(data[key], key, allow_null=True, low=1, high=100000))
    for field in BOOL_FIELDS:
        key = _camel(field)
        if key in data:
            setattr(program, field, bool(data[key]))
    if "startsAt" in data:
        program.starts_at = _when(data["startsAt"], "startsAt")
    if "endsAt" in data:
        program.ends_at = _when(data["endsAt"], "endsAt")
    if program.starts_at and program.ends_at and program.ends_at <= program.starts_at:
        raise ValidationError({"endsAt": "Must be after the start."})
    if creating and data.get("isPersonal"):
        program.is_personal = True
    if "terms" in data:
        raw = data.get("terms") or {}
        if not isinstance(raw, dict):
            raise ValidationError({"terms": "Expected text per language."})
        program.terms = {lang: str(raw.get(lang) or "").strip()[:2000] for lang in ("fa", "en", "ar") if raw.get(lang)}
    if program.referrer_reward == 0 and program.referee_reward == 0 and program.active:
        raise ValidationError({"referrerReward": "Give at least one side a reward, or turn the program off."})

    program.updated_by = actor
    program.save()
    PlatformSettingChange.objects.create(
        key=f"{SETTINGS_KEY}:{program.id}", previous_value=before,
        new_value=serialize_program(program, with_stats=False), reason=(reason or "")[:500], changed_by=actor,
    )
    return program


def delete_program(program: ReferralProgram, *, actor) -> None:
    if program.is_default:
        raise ValidationError({"program": "The default program can be turned off, not deleted."})
    if program.referrals.exists():
        raise ValidationError({"program": "This program has referrals; turn it off instead."})
    from platform_settings.models import PlatformSettingChange

    PlatformSettingChange.objects.create(
        key=f"{SETTINGS_KEY}:{program.id}", previous_value=serialize_program(program, with_stats=False),
        new_value=None, reason="deleted", changed_by=actor,
    )
    program.delete()


def _camel(name: str) -> str:
    head, *rest = name.split("_")
    return head + "".join(p.title() for p in rest)


def serialize_program(program: ReferralProgram, *, with_stats: bool = True) -> dict:
    out = {
        "id": str(program.id) if program.pk else None,
        "name": program.name,
        "isDefault": program.is_default,
        "isPersonal": program.is_personal,
        "active": program.active,
        "startsAt": program.starts_at.isoformat() if program.starts_at else None,
        "endsAt": program.ends_at.isoformat() if program.ends_at else None,
        "currency": program.currency,
        "budget": str(program.budget) if program.budget is not None else None,
        "terms": program.terms or {},
    }
    for field in MONEY_FIELDS:
        out[_camel(field)] = str(getattr(program, field))
    for field in INT_FIELDS + OPTIONAL_INT_FIELDS:
        out[_camel(field)] = getattr(program, field)
    for field in ("count_appointments", "review_flagged"):
        out[_camel(field)] = getattr(program, field)
    if with_stats and program.pk:
        spent = program_spent(program)
        out["spent"] = {"paid": str(spent["paid"]), "promised": str(spent["promised"])}
        out["referrals"] = program.referrals.count()
        out["codes"] = program.codes.count()
        now = timezone.now()
        out["running"] = bool(
            program.active and (not program.starts_at or program.starts_at <= now) and (not program.ends_at or program.ends_at > now)
        )
    return out


# ── Customer view ────────────────────────────────────────────────────────────


def summary(user) -> dict:
    code = code_for(user)
    program = current_program(code)
    rows = Referral.objects.filter(referrer=user)
    counts = dict(rows.values_list("status").annotate(n=Count("id")))
    earned = rows.filter(status=ReferralStatus.REWARDED).values("currency").annotate(total=Sum("referrer_amount"))
    waiting = rows.filter(status__in=(ReferralStatus.QUALIFIED, ReferralStatus.REVIEW)).values("currency").annotate(
        total=Sum("referrer_amount")
    )
    invited_by = Referral.objects.filter(referee=user).select_related("referrer").first()
    can_claim = (
        invited_by is None and program is not None
        and user.created_at >= timezone.now() - timedelta(days=program.claim_days)
        and not _has_done_order(user)
    )
    return {
        "code": code.code if code.active else None,
        "active": code.active,
        "program": public_program(program) if program else None,
        "counts": {
            "invited": rows.count(),
            "pending": counts.get(ReferralStatus.PENDING, 0),
            "waiting": counts.get(ReferralStatus.QUALIFIED, 0) + counts.get(ReferralStatus.REVIEW, 0),
            "rewarded": counts.get(ReferralStatus.REWARDED, 0),
        },
        "earned": {r["currency"]: str(_dec(r["total"]).quantize(Decimal("0.01"))) for r in earned},
        "waiting": {r["currency"]: str(_dec(r["total"]).quantize(Decimal("0.01"))) for r in waiting},
        "invitedBy": {
            "name": (invited_by.referrer.first_name or "").strip(),
            "status": _customer_status(invited_by.status),
            "reward": str(invited_by.referee_amount or invited_by.rules.get("referee_reward") or 0),
            "currency": invited_by.currency,
            "deadline": invited_by.qualify_deadline.isoformat(),
        } if invited_by else None,
        "canClaim": can_claim,
    }


def _customer_status(status: str) -> str:
    # Customers never see "review" or why: it looks like the usual hold.
    return ReferralStatus.QUALIFIED if status == ReferralStatus.REVIEW else status


def _masked_name(user) -> str:
    first = (user.first_name or "").strip()
    last = (user.last_name or "").strip()
    if first:
        return f"{first} {last[:1]}." if last else first
    phone = user.phone_number or ""
    return f"•••{phone[-4:]}" if phone else "—"


def my_referrals(user, *, page: int = 1, size: int = 20) -> dict:
    qs = Referral.objects.filter(referrer=user).select_related("referee")
    count = qs.count()
    rows = qs[(page - 1) * size: page * size]
    return {
        "results": [
            {
                "id": str(r.id),
                "friend": _masked_name(r.referee),
                "status": _customer_status(r.status),
                "joinedAt": r.created_at.isoformat(),
                "deadline": r.qualify_deadline.isoformat(),
                "releaseAt": r.release_at.isoformat() if r.release_at else None,
                "reward": str(r.referrer_amount if r.qualified_at else r.rules.get("referrer_reward", "0")),
                "currency": r.currency,
            }
            for r in rows
        ],
        "count": count, "page": page, "pageSize": size,
    }


# ── Notifications ────────────────────────────────────────────────────────────


def _notify(kind: str, referral: Referral) -> None:
    try:
        from notifications import events

        getattr(events, kind)(referral)
    except Exception:
        logger.exception("Referral notification %s failed", kind)
