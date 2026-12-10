"""Menu scans: photos of a printed menu read by AI into a draft, then applied.

Flow: queued → reading → ready (draft editable) → applied
                     ↘ failed            ↘ discarded
Photos are private platform records kept for good (superusers see the
history; owners only when the platform turns that on). Nothing reaches the
live menu until a person applies the reviewed draft.
"""
from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models


class MenuImportStatus(models.TextChoices):
    QUEUED = "queued", "Waiting to be read"
    READING = "reading", "Being read"
    READY = "ready", "Draft ready"
    APPLIED = "applied", "Added to the menu"
    FAILED = "failed", "Could not be read"
    DISCARDED = "discarded", "Discarded"


class MenuImportSource(models.TextChoices):
    PHOTOS = "photos", "Photos"
    PDF = "pdf", "PDF file"
    TEXT = "text", "Pasted text"
    EXCEL = "excel", "Excel file"
    LINK = "link", "Web page"
    VOICE = "voice", "Voice"


# Sources read as images (pages); the others reach the AI as text.
IMAGE_SOURCES = (MenuImportSource.PHOTOS, MenuImportSource.PDF)

OPEN_STATUSES = (MenuImportStatus.QUEUED, MenuImportStatus.READING, MenuImportStatus.READY)
# Failures that are the platform's fault (no provider, outage): never counted
# against the branch's daily limit and refunded when prepaid.
PLATFORM_FAILURE_CODES = ("no_provider", "provider_unavailable", "internal_error")


class MenuImport(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey("tenants.Tenant", on_delete=models.PROTECT, related_name="menu_imports")
    branch = models.ForeignKey("tenants.Branch", on_delete=models.PROTECT, related_name="menu_imports")
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    status = models.CharField(
        max_length=12, choices=MenuImportStatus.choices, default=MenuImportStatus.QUEUED, db_index=True
    )
    source = models.CharField(max_length=10, choices=MenuImportSource.choices, default=MenuImportSource.PHOTOS)
    # UploadAsset ids (purpose menu_scan), in page order: the photos, or a
    # PDF's pages once they are rendered.
    pages = models.JSONField(default=list)
    # Billed units: photos, PDF pages, 1 for text / Excel / a link, minutes of voice.
    pages_count = models.PositiveSmallIntegerField(default=0)
    # The PDF, Excel or audio file (UploadAsset, purpose menu_source).
    source_asset = models.UUIDField(null=True, blank=True)
    # What the AI read as text: the pasted text, the sheet, the page's text or
    # the voice transcript (kept as the scan's record).
    source_text = models.TextField(blank=True)
    source_url = models.URLField(max_length=2000, blank=True)
    audio_seconds = models.PositiveIntegerField(null=True, blank=True)

    provider = models.ForeignKey(
        "ai.AIProvider", null=True, blank=True, on_delete=models.SET_NULL, related_name="menu_imports"
    )
    provider_name = models.CharField(max_length=100, blank=True)
    model = models.CharField(max_length=120, blank=True)
    attempts = models.JSONField(default=list, blank=True)  # provider attempts of the last read
    usage = models.JSONField(default=dict, blank=True)
    raw_result = models.JSONField(default=dict, blank=True)

    draft = models.JSONField(default=dict, blank=True)
    draft_version = models.PositiveIntegerField(default=0)
    summary = models.JSONField(default=dict, blank=True)

    error_code = models.CharField(max_length=40, blank=True)
    error_message = models.TextField(blank=True)

    # Billing (see menu.services.menu_import.billing).
    prepaid = models.BooleanField(default=False, help_text="Paid when created (daily failure allowance was used up).")
    free_pages_used = models.PositiveSmallIntegerField(default=0)
    paid_pages = models.PositiveSmallIntegerField(default=0)
    price_per_page = models.DecimalField(max_digits=20, decimal_places=4, null=True, blank=True)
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
    read_started_at = models.DateTimeField(null=True, blank=True)
    read_finished_at = models.DateTimeField(null=True, blank=True)
    # When it ended (applied / failed / discarded); failures are counted per day by this.
    closed_at = models.DateTimeField(null=True, blank=True, db_index=True)

    class Meta:
        db_table = "menu_import"
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["branch", "status"])]

    def __str__(self) -> str:
        return f"{self.branch_id} scan {self.id} ({self.status})"

    @property
    def counts_as_failure(self) -> bool:
        if self.status == MenuImportStatus.DISCARDED:
            return True
        return self.status == MenuImportStatus.FAILED and self.error_code not in PLATFORM_FAILURE_CODES
