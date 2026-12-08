"""A business's own loyalty club (per tenant; points never move between businesses).

* Points are earned on the server only: when an order is done or an
  appointment is completed, at the business's own rate (spend per point, per
  currency). Nothing a customer sends can add points.
* Tiers follow lifetime points; the thresholds are the business's.
* A reward costs points and gives a short code; staff mark it used in the
  console and apply it in person. An unused code can be given back.
* Points can expire after ``expiry_months`` without activity (off by default).

Every change of points is a ``LoyaltyTransaction`` with a unique key, so
the same order or redemption is never counted twice.
"""
import secrets
import uuid

from django.conf import settings
from django.db import models

TIERS = ("bronze", "silver", "gold", "platinum")
DEFAULT_THRESHOLDS = {"silver": 1000, "gold": 5000, "platinum": 15000}
# Spend for one point, per currency (a business changes these).
DEFAULT_SPEND_PER_POINT = {"IRT": "10000", "IRR": "100000", "USD": "1", "EUR": "1", "USDT": "1"}
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O or 1/I


class LoyaltyProgram(models.Model):
    tenant = models.OneToOneField("tenants.Tenant", on_delete=models.CASCADE, related_name="loyalty_program")
    enabled = models.BooleanField(default=False)
    spend_per_point = models.JSONField(default=dict, blank=True)
    silver_at = models.PositiveIntegerField(default=DEFAULT_THRESHOLDS["silver"])
    gold_at = models.PositiveIntegerField(default=DEFAULT_THRESHOLDS["gold"])
    platinum_at = models.PositiveIntegerField(default=DEFAULT_THRESHOLDS["platinum"])
    # 0 = points never expire.
    expiry_months = models.PositiveSmallIntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def thresholds(self) -> dict:
        return {"bronze": 0, "silver": self.silver_at, "gold": self.gold_at, "platinum": self.platinum_at}

    def tier_for(self, lifetime: int) -> str:
        tier = "bronze"
        for name, at in self.thresholds().items():
            if lifetime >= at:
                tier = name
        return tier

    def rates(self) -> dict:
        return {**DEFAULT_SPEND_PER_POINT, **(self.spend_per_point or {})}


class LoyaltyAccount(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="loyalty_accounts")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="loyalty_accounts")
    points = models.IntegerField(default=0)
    lifetime_points = models.IntegerField(default=0)
    last_activity_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["tenant", "user"], name="loyalty_account_once_per_tenant")]
        indexes = [models.Index(fields=["tenant", "-lifetime_points"])]


class TransactionType(models.TextChoices):
    EARN = "earn", "Earn"
    REDEEM = "redeem", "Redeem"
    RETURN = "return", "Returned code"
    EXPIRE = "expire", "Expire"
    ADJUSTMENT = "adjustment", "Adjustment"
    REVERSAL = "reversal", "Reversal"


class LoyaltyTransaction(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    account = models.ForeignKey(LoyaltyAccount, on_delete=models.CASCADE, related_name="transactions")
    type = models.CharField(max_length=20, choices=TransactionType.choices)
    points = models.IntegerField()
    # Whether ``points`` also moved lifetime points (earn, reversal, adjustment).
    counts_lifetime = models.BooleanField(default=False)
    description = models.CharField(max_length=255, blank=True, default="")
    key = models.CharField(max_length=120, unique=True)
    order = models.ForeignKey("orders.Order", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    appointment = models.ForeignKey(
        "appointments.Appointment", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["account", "-created_at"])]


class LoyaltyReward(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="loyalty_rewards")
    name = models.CharField(max_length=120)
    description = models.CharField(max_length=500, blank=True, default="")
    points_cost = models.PositiveIntegerField()
    minimum_tier = models.CharField(max_length=10, blank=True, default="")
    active = models.BooleanField(default=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sort_order", "points_cost", "name"]


class RedemptionStatus(models.TextChoices):
    ISSUED = "issued", "Issued"
    USED = "used", "Used"
    RETURNED = "returned", "Returned"


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))


class Redemption(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="loyalty_redemptions")
    account = models.ForeignKey(LoyaltyAccount, on_delete=models.CASCADE, related_name="redemptions")
    reward = models.ForeignKey(LoyaltyReward, on_delete=models.SET_NULL, null=True, blank=True, related_name="redemptions")
    reward_name = models.CharField(max_length=120)
    points = models.PositiveIntegerField()
    code = models.CharField(max_length=12)
    status = models.CharField(max_length=10, choices=RedemptionStatus.choices, default=RedemptionStatus.ISSUED)
    used_at = models.DateTimeField(null=True, blank=True)
    used_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    used_branch = models.ForeignKey("tenants.Branch", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [models.UniqueConstraint(fields=["tenant", "code"], name="loyalty_code_unique_per_tenant")]
