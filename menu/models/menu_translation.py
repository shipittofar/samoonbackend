"""AI translation runs: a branch's menu text translated to one language.

Flow: queued → working → ready (draft editable on the translations page)
      → applied / discarded, or failed.
Nothing reaches the public menu until a person saves the reviewed draft.
"""
from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models


class MenuTranslationStatus(models.TextChoices):
    QUEUED = "queued", "Waiting"
    WORKING = "working", "Translating"
    READY = "ready", "Ready to review"
    APPLIED = "applied", "Saved to the menu"
    FAILED = "failed", "Could not be translated"
    DISCARDED = "discarded", "Discarded"


TRANSLATION_OPEN = (MenuTranslationStatus.QUEUED, MenuTranslationStatus.WORKING, MenuTranslationStatus.READY)


class MenuTranslation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="menu_translations")
    branch = models.ForeignKey("tenants.Branch", on_delete=models.PROTECT, related_name="menu_translations")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    language = models.CharField(max_length=10)
    only_missing = models.BooleanField(default=True)
    status = models.CharField(
        max_length=12, choices=MenuTranslationStatus.choices, default=MenuTranslationStatus.QUEUED, db_index=True
    )
    entries_count = models.PositiveIntegerField(default=0)
    # [{"kind", "id", "name", "description"}] in the target language.
    draft = models.JSONField(default=list, blank=True)

    provider = models.ForeignKey(
        "ai.AIProvider", null=True, blank=True, on_delete=models.SET_NULL, related_name="menu_translations"
    )
    provider_name = models.CharField(max_length=100, blank=True)
    model = models.CharField(max_length=120, blank=True)
    attempts = models.JSONField(default=list, blank=True)
    usage = models.JSONField(default=dict, blank=True)
    error_code = models.CharField(max_length=40, blank=True)
    error_message = models.TextField(blank=True)

    # Billing: the first run per language is free; others are paid up front
    # and refunded when the run fails.
    free = models.BooleanField(default=False)
    price = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
    currency = models.CharField(max_length=10, blank=True)
    charge_tx = models.ForeignKey(
        "wallet.LedgerTransaction", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    refund_tx = models.ForeignKey(
        "wallet.LedgerTransaction", null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    apply_result = models.JSONField(default=dict, blank=True)
    applied_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        db_table = "menu_translation"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["branch", "language", "status"])]

    def __str__(self) -> str:
        return f"{self.branch_id} translation {self.language} ({self.status})"
