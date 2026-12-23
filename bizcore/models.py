"""Shared by the business modules: which are on, who approved what, history,
once-only requests, and events that must not be lost.

Money and stock never live here, only what surrounds them.
"""
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q

from core.models.append_only import AppendOnlyModel

USER = settings.AUTH_USER_MODEL


class Module(models.TextChoices):
    INVENTORY = "inventory", "Inventory"


class ModuleStatus(models.TextChoices):
    OFF = "off", "Off"
    SETUP = "setup", "Being set up"  # numbers are still a trial
    ACTIVE = "active", "On"
    PAUSED = "paused", "Paused"  # readable, nothing can be written


class BusinessModule(models.Model):
    """Whether a business uses a module. No row means off. The server checks it
    on every request (``services.modules.require``); hiding a menu is not enough."""

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="business_modules")
    module = models.CharField(max_length=20, choices=Module.choices)
    status = models.CharField(max_length=10, choices=ModuleStatus.choices, default=ModuleStatus.OFF)
    version = models.PositiveIntegerField(default=0)
    changed_by = models.ForeignKey(USER, null=True, on_delete=models.PROTECT, related_name="+")
    changed_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "biz_module"
        constraints = [models.UniqueConstraint(fields=["tenant", "module"], name="biz_module_once")]


class LegalEntity(models.Model):
    """The company behind part of a business. Most have one; branches of a
    franchise may belong to different ones, and goods between two companies are
    a sale, not a transfer."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="legal_entities")
    name = models.CharField(max_length=200)
    is_default = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "biz_legal_entity"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "name"], name="biz_legal_entity_name"),
            models.UniqueConstraint(fields=["tenant"], condition=Q(is_default=True), name="biz_legal_entity_default"),
        ]


class ApprovalMode(models.TextChoices):
    NONE = "none", "No approval"
    REVIEW = "review", "Recorded at once, reviewed later"
    BEFORE = "before", "Approved before it counts"


class ApprovalPolicy(models.Model):
    """From this value up, this action needs this. The owner's own limits; an
    action without any row always needs approval before it counts."""

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="approval_policies")
    # A stock site; empty = the whole business. A site's rows replace the business's.
    site_id = models.UUIDField(null=True, blank=True)
    action = models.CharField(max_length=60)
    min_value = models.DecimalField(max_digits=20, decimal_places=4, default=0)
    mode = models.CharField(max_length=10, choices=ApprovalMode.choices)
    required_count = models.PositiveSmallIntegerField(default=1)
    updated_by = models.ForeignKey(USER, null=True, on_delete=models.PROTECT, related_name="+")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "biz_approval_policy"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "action", "min_value"], condition=Q(site_id__isnull=True),
                                    name="biz_policy_business"),
            models.UniqueConstraint(fields=["tenant", "site_id", "action", "min_value"],
                                    condition=Q(site_id__isnull=False), name="biz_policy_site"),
            models.CheckConstraint(condition=Q(min_value__gte=0) & Q(required_count__gte=1), name="biz_policy_valid"),
        ]


class ApprovalStatus(models.TextChoices):
    PENDING = "pending", "Waiting"
    APPROVED = "approved", "Approved"
    REJECTED = "rejected", "Rejected"
    CANCELLED = "cancelled", "Withdrawn"
    USED = "used", "Approved and carried out"


class ApprovalRequest(models.Model):
    """Asking for one exact thing. ``content_hash`` is what was asked for: if it
    changes afterwards, the approval no longer fits and cannot be used."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="approval_requests")
    site_id = models.UUIDField(null=True, blank=True)
    action = models.CharField(max_length=60)
    object_id = models.UUIDField()
    content_hash = models.CharField(max_length=64)
    # Empty = not known. Only shown to people who may see costs.
    value = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    reason = models.CharField(max_length=500)
    required_count = models.PositiveSmallIntegerField(default=1)
    status = models.CharField(max_length=10, choices=ApprovalStatus.choices, default=ApprovalStatus.PENDING)
    requested_by = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "biz_approval_request"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["tenant", "status", "created_at"], name="biz_approval_queue")]
        constraints = [
            models.UniqueConstraint(fields=["object_id"], condition=Q(status__in=["pending", "approved"]),
                                    name="biz_approval_one_open"),
            models.CheckConstraint(condition=~Q(reason=""), name="biz_approval_reason"),
        ]


class ApprovalDecision(AppendOnlyModel):
    request = models.ForeignKey(ApprovalRequest, on_delete=models.PROTECT, related_name="decisions")
    user = models.ForeignKey(USER, on_delete=models.PROTECT, related_name="+")
    approved = models.BooleanField()
    note = models.CharField(max_length=500, blank=True, default="")
    # An owner working alone may approve their own request; it is said openly.
    own_request = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "biz_approval_decision"
        constraints = [models.UniqueConstraint(fields=["request", "user"], name="biz_decision_once")]


class BusinessAudit(AppendOnlyModel):
    """Who did what, when and why, for everything sensitive that is not itself a
    stock or money record."""

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="+")
    site_id = models.UUIDField(null=True, blank=True)
    # Empty only for work the system did by itself.
    actor = models.ForeignKey(USER, null=True, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(USER, null=True, on_delete=models.PROTECT, related_name="+")
    action = models.CharField(max_length=60)
    object_type = models.CharField(max_length=60)
    object_id = models.CharField(max_length=64)
    before = models.JSONField(default=dict, blank=True)
    after = models.JSONField(default=dict, blank=True)
    reason = models.CharField(max_length=500, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "biz_audit"
        ordering = ["-id"]
        indexes = [
            models.Index(fields=["tenant", "-id"], name="biz_audit_tenant"),
            models.Index(fields=["object_type", "object_id"], name="biz_audit_object"),
        ]


class RequestKey(models.Model):
    """A request that was carried out; the same key again returns its result."""

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.CASCADE, related_name="+")
    actor = models.ForeignKey(USER, on_delete=models.CASCADE, related_name="+")
    action = models.CharField(max_length=60)
    key = models.CharField(max_length=100)
    fingerprint = models.CharField(max_length=64)
    result_id = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "biz_request_key"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "actor", "action", "key"], name="biz_request_key_once")
        ]


class DomainEvent(AppendOnlyModel):
    """Something that happened, stored in the same transaction as the thing
    itself: both are there or neither is."""

    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="+")
    type = models.CharField(max_length=60)
    # "<type>:<object>": the same event can never be stored twice.
    key = models.CharField(max_length=200, unique=True)
    payload = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "biz_event"


class DeliveryStatus(models.TextChoices):
    PENDING = "pending", "Waiting"
    DONE = "done", "Done"
    FAILED = "failed", "Needs a person"


class EventDelivery(models.Model):
    """One event for one consumer. Never removed when it fails: it waits, is
    tried again, and in the end is left for a person to see."""

    event = models.ForeignKey(DomainEvent, on_delete=models.PROTECT, related_name="deliveries")
    consumer = models.CharField(max_length=60)
    status = models.CharField(max_length=10, choices=DeliveryStatus.choices, default=DeliveryStatus.PENDING)
    attempts = models.PositiveSmallIntegerField(default=0)
    next_try_at = models.DateTimeField()
    last_error = models.TextField(blank=True, default="")
    done_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "biz_event_delivery"
        constraints = [models.UniqueConstraint(fields=["event", "consumer"], name="biz_delivery_once")]
        indexes = [models.Index(fields=["next_try_at"], condition=Q(status="pending"), name="biz_delivery_due")]
