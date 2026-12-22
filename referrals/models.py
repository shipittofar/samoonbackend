"""Referrals: a customer invites a friend; both get wallet credit once the
friend's first order (or appointment) is done.

- ``ReferralProgram``: the rules superusers edit. One program is the default;
  others are campaigns (dates) or personal programs given to one code.
- ``ReferralCode``: each user's own code (one per user, made on first ask).
- ``Referral``: one invited friend. Holds a copy of the rules from the moment
  the friend joined, so later rule changes never rewrite old referrals.
- ``ReferralEvent``: what happened to a referral, by whom, and why.

Status flow::

    pending ─(qualifying order)→ qualified ─(hold over)→ rewarded ─(refund)→ reversed
       │                         │   └─(order refunded)→ pending / expired
       │                         └─(flagged)→ review ─(superuser)→ qualified / rejected
       └─(window over)→ expired          any open state ─(superuser)→ rejected
"""
from __future__ import annotations

import secrets
import uuid

from django.conf import settings
from django.db import models

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I
CODE_LENGTH = 7


def new_code() -> str:
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LENGTH))


class ReferralProgram(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=120)
    # The program new referrals join when no campaign or personal program applies.
    is_default = models.BooleanField(default=False)
    # Personal programs are only used by the codes they are given to.
    is_personal = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    starts_at = models.DateTimeField(null=True, blank=True)
    ends_at = models.DateTimeField(null=True, blank=True)

    currency = models.CharField(max_length=10, default="IRT")
    referrer_reward = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    referee_reward = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    # The friend's first done order or appointment must reach this (in ``currency``).
    min_order_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    count_appointments = models.BooleanField(default=True)
    # Days after joining in which the friend's first order must be done.
    qualify_days = models.PositiveIntegerField(default=30)
    # Days a qualified referral waits before the money is paid (refund window).
    hold_days = models.PositiveIntegerField(default=7)
    # Days a link visit is remembered in the browser before signup.
    attribution_days = models.PositiveIntegerField(default=30)
    # Days after signup in which a friend may still type a code (before any order).
    claim_days = models.PositiveIntegerField(default=7)

    # Limits (empty = no limit).
    max_per_referrer_month = models.PositiveIntegerField(null=True, blank=True)
    max_per_referrer_total = models.PositiveIntegerField(null=True, blank=True)
    budget = models.DecimalField(max_digits=16, decimal_places=2, null=True, blank=True)
    # Fraud checks.
    max_signups_per_ip_day = models.PositiveIntegerField(default=3)
    review_flagged = models.BooleanField(default=True)

    # Short text shown to customers: {"fa": "...", "en": "...", "ar": "..."}.
    terms = models.JSONField(default=dict, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )

    class Meta:
        ordering = ["-is_default", "-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["is_default"], condition=models.Q(is_default=True), name="uniq_default_referral_program"),
        ]

    def __str__(self) -> str:
        return self.name

    RULE_FIELDS = (
        "currency", "referrer_reward", "referee_reward", "min_order_amount", "count_appointments",
        "qualify_days", "hold_days", "attribution_days", "claim_days", "max_per_referrer_month",
        "max_per_referrer_total", "max_signups_per_ip_day", "review_flagged",
    )

    def snapshot(self) -> dict:
        out = {}
        for name in self.RULE_FIELDS:
            value = getattr(self, name)
            out[name] = str(value) if hasattr(value, "quantize") else value
        out["program_name"] = self.name
        return out


class ReferralCode(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="referral_code")
    code = models.CharField(max_length=20, unique=True)
    active = models.BooleanField(default=True)
    # A personal program (e.g. a partner with a bigger reward); empty = the usual one.
    program = models.ForeignKey(ReferralProgram, null=True, blank=True, on_delete=models.SET_NULL, related_name="codes")
    note = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self) -> str:
        return self.code


class ReferralStatus(models.TextChoices):
    PENDING = "pending", "Waiting for the first order"
    QUALIFIED = "qualified", "Qualified, on hold"
    REVIEW = "review", "Waiting for a superuser"
    REWARDED = "rewarded", "Rewarded"
    REJECTED = "rejected", "Rejected"
    REVERSED = "reversed", "Reversed"
    EXPIRED = "expired", "Expired"


OPEN_STATUSES = (ReferralStatus.PENDING, ReferralStatus.QUALIFIED, ReferralStatus.REVIEW)
COUNTED_STATUSES = (ReferralStatus.QUALIFIED, ReferralStatus.REVIEW, ReferralStatus.REWARDED)


class ReferralSource(models.TextChoices):
    LINK = "link", "Invite link"
    CODE = "code", "Typed at signup"
    CLAIM = "claim", "Typed after signup"
    ADMIN = "admin", "Added by a superuser"


class Referral(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    referrer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="referrals_made")
    # Each person can be invited only once.
    referee = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="referred_by")
    code = models.CharField(max_length=20)
    program = models.ForeignKey(ReferralProgram, null=True, blank=True, on_delete=models.SET_NULL, related_name="referrals")
    rules = models.JSONField(default=dict)
    status = models.CharField(max_length=12, choices=ReferralStatus.choices, default=ReferralStatus.PENDING, db_index=True)
    source = models.CharField(max_length=10, choices=ReferralSource.choices, default=ReferralSource.CODE)

    signup_ip = models.GenericIPAddressField(null=True, blank=True)
    device_id = models.CharField(max_length=64, blank=True)
    flags = models.JSONField(default=list, blank=True)

    qualify_deadline = models.DateTimeField()
    qualified_at = models.DateTimeField(null=True, blank=True)
    release_at = models.DateTimeField(null=True, blank=True)
    rewarded_at = models.DateTimeField(null=True, blank=True)

    order = models.ForeignKey("orders.Order", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    appointment = models.ForeignKey(
        "appointments.Appointment", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    order_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    currency = models.CharField(max_length=10, default="IRT")
    # Decided when the referral qualifies (a limit may make the referrer's 0).
    referrer_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    referee_amount = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    referrer_tx = models.ForeignKey(
        "wallet.LedgerTransaction", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    referee_tx = models.ForeignKey(
        "wallet.LedgerTransaction", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    reason = models.CharField(max_length=300, blank=True)

    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["referrer", "status"]),
            models.Index(fields=["status", "release_at"]),
            models.Index(fields=["signup_ip", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.referrer_id} → {self.referee_id} ({self.status})"


class ReferralEvent(models.Model):
    referral = models.ForeignKey(Referral, on_delete=models.CASCADE, related_name="events")
    action = models.CharField(max_length=30)
    note = models.CharField(max_length=300, blank=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]
