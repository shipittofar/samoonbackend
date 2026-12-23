"""Loyalty: earning, rewards and codes, expiry, and the console (see loyalty/models.py)."""
from __future__ import annotations

import logging
from datetime import timedelta
from decimal import ROUND_FLOOR, Decimal, InvalidOperation

from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from core.exceptions import (
    LoyaltyDisabledException,
    NotEnoughPointsException,
    RedemptionClosedException,
    RedemptionNotFoundException,
    RewardNotFoundException,
    RewardTierTooLowException,
    RewardUnavailableException,
)
from loyalty.models import (
    TIERS,
    LoyaltyAccount,
    LoyaltyProgram,
    LoyaltyReward,
    LoyaltyTransaction,
    Redemption,
    RedemptionStatus,
    TransactionType,
    new_code,
)

logger = logging.getLogger(__name__)

VIEW = "loyalty.view"
MANAGE = "loyalty.manage"
# Who may mark a customer's code used at the counter (cashiers and waiters have orders.manage).
USE_CODE = ("loyalty.manage", "orders.manage", "reservations.manage")
MAX_POINTS = 10_000_000


# ── Permissions (tenant level, as for reviews) ───────────────────────────────


def can(user, tenant_id, *slugs: str) -> bool:
    if not user or not user.is_authenticated:
        return False
    from access.authorization.tenant_access import TenantOwnerChecker
    from access.selectors.permission_dal import permission_selector

    if TenantOwnerChecker().is_owner(user=user, tenant_id=tenant_id):
        return True
    return permission_selector.user_has_permissions(
        user_id=user.id, tenant_id=tenant_id, permission_slugs=list(slugs), require_all=False
    )


def require(user, tenant_id, *slugs: str) -> None:
    if not can(user, tenant_id, *slugs):
        raise PermissionDenied(f"You do not have the required permission(s): {', '.join(slugs)}.")


# ── Program ──────────────────────────────────────────────────────────────────


def program_for(tenant) -> LoyaltyProgram:
    row = LoyaltyProgram.objects.filter(tenant=tenant).first()
    return row or LoyaltyProgram(tenant=tenant)


def points_for(program: LoyaltyProgram, amount, currency: str) -> int:
    """Whole points for spending ``amount`` in ``currency`` (0 when the business set no rate for it)."""
    try:
        per = Decimal(str(program.rates().get((currency or "").upper(), "0")))
        value = Decimal(str(amount or 0))
    except (InvalidOperation, TypeError):
        return 0
    if per <= 0 or value <= 0:
        return 0
    return min(int((value / per).to_integral_value(rounding=ROUND_FLOOR)), MAX_POINTS)


def save_program(tenant, data: dict) -> LoyaltyProgram:
    row, _ = LoyaltyProgram.objects.get_or_create(tenant=tenant)
    for field in ("enabled", "silver_at", "gold_at", "platinum_at", "expiry_months"):
        if field in data:
            setattr(row, field, data[field])
    if "spend_per_point" in data:
        clean = {}
        for code, value in (data["spend_per_point"] or {}).items():
            try:
                per = Decimal(str(value))
            except (InvalidOperation, TypeError):
                raise ValidationError({"spend_per_point": f"Not a number for {code}."})
            if per < 0:
                raise ValidationError({"spend_per_point": f"Must be zero or more for {code}."})
            clean[str(code).upper()[:10]] = format(per.normalize(), "f") if per else "0"
        row.spend_per_point = clean
    if not row.silver_at < row.gold_at < row.platinum_at:
        raise ValidationError({"thresholds": "Silver < gold < platinum."})
    row.save()
    return row


# ── Accounts and the ledger ──────────────────────────────────────────────────


def _account_for_update(tenant, user) -> LoyaltyAccount:
    account, _ = LoyaltyAccount.objects.get_or_create(tenant=tenant, user=user)
    return LoyaltyAccount.objects.select_for_update().get(pk=account.pk)


def _post(account: LoyaltyAccount, *, type_: str, points: int, key: str, lifetime: bool = False,
          description: str = "", **refs) -> LoyaltyTransaction | None:
    """Caller holds a lock on ``account``. Once per ``key``."""
    if LoyaltyTransaction.objects.filter(key=key).exists():
        return None
    try:
        with transaction.atomic():
            tx = LoyaltyTransaction.objects.create(
                account=account, type=type_, points=points, counts_lifetime=lifetime, key=key,
                description=description[:255], **refs,
            )
    except IntegrityError:
        return None
    account.points += points
    if lifetime:
        account.lifetime_points = max(0, account.lifetime_points + points)
    account.last_activity_at = timezone.now()
    account.save(update_fields=["points", "lifetime_points", "last_activity_at", "updated_at"])
    return tx


def _earn(*, tenant, user, amount, currency: str, key: str, description: str, **refs) -> LoyaltyTransaction | None:
    if user is None:
        return None
    program = program_for(tenant)
    if not program.pk or not program.enabled:
        return None
    points = points_for(program, amount, currency)
    if points <= 0:
        return None
    account = _account_for_update(tenant, user)
    tx = _post(account, type_=TransactionType.EARN, points=points, key=key, lifetime=True, description=description, **refs)
    if tx is not None:
        from notifications import events as notification_events

        notification_events.loyalty_points_earned(account, tx)
    return tx


def _safely(fn, *args, **kwargs):
    """Loyalty never breaks an order or appointment."""
    try:
        with transaction.atomic():
            return fn(*args, **kwargs)
    except Exception:
        logger.exception("Loyalty %s failed", fn.__name__)
        return None


def on_order_done(order) -> LoyaltyTransaction | None:
    return _safely(
        _earn, tenant=order.branch.tenant, user=order.customer, amount=order.total - order.refunded_amount, currency=order.currency or "IRT",
        key=f"earn:order:{order.id}", description=f"Order {order.order_number}", order=order,
    )


def on_appointment_done(appointment) -> LoyaltyTransaction | None:
    return _safely(
        _earn, tenant=appointment.branch.tenant, user=appointment.customer, amount=appointment.price,
        currency=appointment.currency or "IRT", key=f"earn:appointment:{appointment.id}",
        description=appointment.service_name, appointment=appointment,
    )


def _reverse(key: str, *, reason: str) -> LoyaltyTransaction | None:
    earned = LoyaltyTransaction.objects.filter(key=key).select_related("account").first()
    if earned is None:
        return None
    account = LoyaltyAccount.objects.select_for_update().get(pk=earned.account_id)
    # Never below zero: points already spent stay spent. The tier drops by all of it.
    back = -min(earned.points, max(account.points, 0))
    tx = _post(
        account, type_=TransactionType.REVERSAL, points=back, key=f"reverse:{key}",
        description=reason, order_id=earned.order_id, appointment_id=earned.appointment_id,
    )
    if tx is not None:
        account.lifetime_points = max(0, account.lifetime_points - earned.points)
        account.save(update_fields=["lifetime_points", "updated_at"])
    return tx


def _reverse_share(key: str, *, before: Decimal, after: Decimal, step_key: str, reason: str) -> LoyaltyTransaction | None:
    """Take back the points for the share of the money refunded (0..1): from
    ``before`` this refund to ``after`` it."""
    earned = LoyaltyTransaction.objects.filter(key=key).select_related("account").first()
    if earned is None:
        return None
    lost = int(earned.points * after) - int(earned.points * before)
    if lost <= 0:
        return None
    account = LoyaltyAccount.objects.select_for_update().get(pk=earned.account_id)
    tx = _post(
        account, type_=TransactionType.REVERSAL, points=-min(lost, max(account.points, 0)), key=f"reverse:{step_key}",
        description=reason, order_id=earned.order_id,
    )
    if tx is not None:
        account.lifetime_points = max(0, account.lifetime_points - lost)
        account.save(update_fields=["lifetime_points", "updated_at"])
    return tx


def on_order_partly_refunded(order, *, before: Decimal, after: Decimal, refund_id) -> LoyaltyTransaction | None:
    """Part of a finished order was given back; ``before`` / ``after``: the
    share of the order refunded until now and with this refund."""
    return _safely(
        _reverse_share, f"earn:order:{order.id}", before=before, after=after,
        step_key=f"refund:{refund_id}", reason=f"Order {order.order_number} partly refunded",
    )


def on_order_refunded(order) -> LoyaltyTransaction | None:
    """An order that earned points was cancelled or refunded: take them back."""
    return _safely(_reverse, f"earn:order:{order.id}", reason=f"Order {order.order_number} refunded")


# ── Customer ─────────────────────────────────────────────────────────────────


def _tenant(tenant_id):
    from tenants.models import Tenant

    tenant = Tenant.objects.filter(id=tenant_id).first()
    if tenant is None:
        raise RewardNotFoundException("Business not found.")
    return tenant


def open_rewards(tenant):
    now = timezone.now()
    return LoyaltyReward.objects.filter(tenant=tenant, active=True).filter(Q(expires_at__isnull=True) | Q(expires_at__gt=now))


def tier_progress(program: LoyaltyProgram, lifetime: int) -> dict:
    tier = program.tier_for(lifetime)
    thresholds = program.thresholds()
    i = TIERS.index(tier)
    nxt = TIERS[i + 1] if i + 1 < len(TIERS) else None
    return {
        "tier": tier,
        "next_tier": nxt,
        "points_to_next": max(0, thresholds[nxt] - lifetime) if nxt else 0,
        "thresholds": thresholds,
    }


def summary(*, tenant_id, user) -> dict:
    """The club as one customer sees it (no account yet = zero points)."""
    tenant = _tenant(tenant_id)
    program = program_for(tenant)
    account = LoyaltyAccount.objects.filter(tenant=tenant, user=user).first() if user and user.is_authenticated else None
    lifetime = account.lifetime_points if account else 0
    codes = (
        list(Redemption.objects.filter(account=account, status=RedemptionStatus.ISSUED)) if account else []
    )
    return {
        "tenant": tenant,
        "program": program,
        "account": account,
        "progress": tier_progress(program, lifetime),
        "rewards": list(open_rewards(tenant)) if program.enabled else [],
        "codes": codes,
    }


def transactions(*, tenant_id, user):
    return LoyaltyTransaction.objects.filter(account__tenant_id=tenant_id, account__user=user).select_related("account")


def my_clubs(*, user, since=None):
    """With ``since``, each account also carries ``earned_since``: points earned
    from then on, less any taken back on a refund (the day route's summary)."""
    qs = (
        LoyaltyAccount.objects.filter(user=user, tenant__loyalty_program__enabled=True)
        .select_related("tenant", "tenant__loyalty_program")
        .order_by("-last_activity_at")
    )
    if since is not None:
        qs = qs.annotate(earned_since=Sum(
            "transactions__points",
            filter=Q(
                transactions__type__in=[TransactionType.EARN, TransactionType.REVERSAL],
                transactions__created_at__gte=since,
            ),
        ))
    return qs


def redeem(*, tenant_id, reward_id, user) -> Redemption:
    tenant = _tenant(tenant_id)
    program = program_for(tenant)
    if not program.enabled:
        raise LoyaltyDisabledException()
    reward = open_rewards(tenant).filter(id=reward_id).first()
    if reward is None:
        raise RewardUnavailableException()
    with transaction.atomic():
        account = _account_for_update(tenant, user)
        if reward.minimum_tier and TIERS.index(program.tier_for(account.lifetime_points)) < TIERS.index(reward.minimum_tier):
            raise RewardTierTooLowException()
        if account.points < reward.points_cost:
            raise NotEnoughPointsException()
        for _ in range(10):
            code = new_code()
            if not Redemption.objects.filter(tenant=tenant, code=code).exists():
                break
        row = Redemption.objects.create(
            tenant=tenant, account=account, reward=reward, reward_name=reward.name, points=reward.points_cost, code=code,
        )
        _post(account, type_=TransactionType.REDEEM, points=-reward.points_cost, key=f"redeem:{row.id}",
              description=reward.name)
    return row


def give_back(*, redemption_id, user) -> Redemption:
    """The customer changes their mind about an unused code: points come back."""
    with transaction.atomic():
        row = Redemption.objects.select_for_update().select_related("account").filter(id=redemption_id).first()
        if row is None or row.account.user_id != user.id:
            raise RedemptionNotFoundException()
        if row.status != RedemptionStatus.ISSUED:
            raise RedemptionClosedException()
        row.status = RedemptionStatus.RETURNED
        row.save(update_fields=["status", "updated_at"])
        account = LoyaltyAccount.objects.select_for_update().get(pk=row.account_id)
        _post(account, type_=TransactionType.RETURN, points=row.points, key=f"return:{row.id}", description=row.reward_name)
    return row


# ── Console ──────────────────────────────────────────────────────────────────


def console_tenant(user, tenant_id, *slugs):
    require(user, tenant_id, *slugs)
    return _tenant(tenant_id)


def save_reward(tenant, data: dict, reward: LoyaltyReward | None = None) -> LoyaltyReward:
    reward = reward or LoyaltyReward(tenant=tenant)
    for field in ("name", "description", "points_cost", "minimum_tier", "active", "expires_at", "sort_order"):
        if field in data:
            setattr(reward, field, data[field] if data[field] is not None or field == "expires_at" else "")
    reward.save()
    return reward


def get_reward(tenant, reward_id) -> LoyaltyReward:
    reward = LoyaltyReward.objects.filter(tenant=tenant, id=reward_id).first()
    if reward is None:
        raise RewardNotFoundException()
    return reward


def find_code(tenant, code: str) -> Redemption:
    row = (
        Redemption.objects.filter(tenant=tenant, code=(code or "").strip().upper())
        .select_related("account__user", "used_branch").first()
    )
    if row is None:
        raise RedemptionNotFoundException()
    return row


def use_code(tenant, redemption_id, *, user, branch_id=None) -> Redemption:
    with transaction.atomic():
        row = Redemption.objects.select_for_update().filter(tenant=tenant, id=redemption_id).first()
        if row is None:
            raise RedemptionNotFoundException()
        if row.status != RedemptionStatus.ISSUED:
            raise RedemptionClosedException()
        row.status = RedemptionStatus.USED
        row.used_at = timezone.now()
        row.used_by = user
        if branch_id:
            from tenants.models import Branch

            row.used_branch = Branch.objects.filter(tenant=tenant, id=branch_id).first()
        row.save(update_fields=["status", "used_at", "used_by", "used_branch", "updated_at"])
    from notifications.live import push_changes

    push_changes([row.account.user_id], ["loyalty"])
    return find_code(tenant, row.code)


def members(tenant, *, search: str = "", user_id=None):
    qs = LoyaltyAccount.objects.filter(tenant=tenant).select_related("user")
    if user_id:
        qs = qs.filter(user_id=user_id)
    if search:
        qs = qs.filter(
            Q(user__first_name__icontains=search) | Q(user__last_name__icontains=search)
            | Q(user__phone_number__icontains=search) | Q(user__email__icontains=search)
        )
    return qs.order_by("-lifetime_points")


def adjust(tenant, account_id, *, points: int, reason: str, actor) -> LoyaltyAccount:
    """A hand correction by the business (counts toward the tier too)."""
    with transaction.atomic():
        account = LoyaltyAccount.objects.select_for_update().filter(tenant=tenant, id=account_id).first()
        if account is None:
            raise RedemptionNotFoundException("Member not found.")
        if account.points + points < 0:
            raise NotEnoughPointsException()
        _post(account, type_=TransactionType.ADJUSTMENT, points=points, lifetime=True,
              key=f"adjust:{account.id}:{timezone.now().timestamp()}", description=reason, actor=actor)
    return LoyaltyAccount.objects.select_related("user").get(pk=account.pk)


def stats(tenant) -> dict:
    from django.db.models import Count, Sum

    accounts = LoyaltyAccount.objects.filter(tenant=tenant)
    since = timezone.now() - timedelta(days=30)
    txs = LoyaltyTransaction.objects.filter(account__tenant=tenant, created_at__gte=since)
    return {
        "members": accounts.count(),
        "active_30d": accounts.filter(last_activity_at__gte=since).count(),
        "points_outstanding": accounts.aggregate(n=Sum("points"))["n"] or 0,
        "earned_30d": txs.filter(type=TransactionType.EARN).aggregate(n=Sum("points"))["n"] or 0,
        "redeemed_30d": -(txs.filter(type=TransactionType.REDEEM).aggregate(n=Sum("points"))["n"] or 0),
        "codes_open": Redemption.objects.filter(tenant=tenant, status=RedemptionStatus.ISSUED).count(),
        "codes_used_30d": Redemption.objects.filter(tenant=tenant, status=RedemptionStatus.USED, used_at__gte=since).count(),
        "by_tier": dict(_tier_counts(tenant)),
    }


def _tier_counts(tenant):
    program = program_for(tenant)
    counts = {t: 0 for t in TIERS}
    for lifetime in LoyaltyAccount.objects.filter(tenant=tenant).values_list("lifetime_points", flat=True).iterator():
        counts[program.tier_for(lifetime)] += 1
    return counts.items()


# ── Expiry (Celery beat, daily) ──────────────────────────────────────────────


def expire_idle(now=None) -> int:
    """Points of members idle for ``expiry_months`` run out (businesses that turned it on)."""
    now = now or timezone.now()
    done = 0
    for program in LoyaltyProgram.objects.filter(enabled=True, expiry_months__gt=0).select_related("tenant"):
        cutoff = now - timedelta(days=30 * program.expiry_months)
        ids = list(
            LoyaltyAccount.objects.filter(tenant=program.tenant, points__gt=0, last_activity_at__lt=cutoff)
            .values_list("id", flat=True)[:1000]
        )
        for pk in ids:
            with transaction.atomic():
                account = LoyaltyAccount.objects.select_for_update().get(pk=pk)
                if account.points <= 0 or (account.last_activity_at and account.last_activity_at >= cutoff):
                    continue
                gone = account.points
                tx = _post(account, type_=TransactionType.EXPIRE, points=-gone,
                           key=f"expire:{account.id}:{now.date().isoformat()}", description="Expired")
                if tx is not None:
                    done += 1
                    from notifications import events as notification_events

                    notification_events.loyalty_points_expired(account, gone)
    return done
