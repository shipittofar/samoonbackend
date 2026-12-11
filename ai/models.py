"""AI providers the platform can call (superusers manage them).

The platform builds no AI infrastructure of its own: every feature calls an
external API through one of these rows. Which provider serves a branch is
decided by the branch's country (see ai.router): a provider is only used for
the countries listed on it, so superusers list the countries each provider's
own terms allow.
"""
from __future__ import annotations

import uuid

from django.conf import settings
from django.db import models


class ProviderKind(models.TextChoices):
    ANTHROPIC = "anthropic", "Anthropic (Claude)"
    # Any service that speaks the OpenAI chat-completions protocol:
    # OpenAI itself, Google Gemini's compatible endpoint, many regional ones.
    OPENAI_COMPATIBLE = "openai_compatible", "OpenAI-compatible API"
    # GapGPT (gapgpt.ir): an Iranian gateway to many models (GPT, Claude,
    # Gemini, DeepSeek…) over the OpenAI protocol, paid in rials.
    GAPGPT = "gapgpt", "GapGPT"


ALL_COUNTRIES = "*"

# GapGPT's API root; api.gapapi.com/v1 is its CDN alternative.
GAPGPT_BASE_URL = "https://api.gapgpt.ir/v1"
GAPGPT_TRANSCRIBE_MODEL = "gapgpt/whisper-1"


class AIProvider(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=100)
    kind = models.CharField(max_length=30, choices=ProviderKind.choices)
    model = models.CharField(max_length=120, help_text="Model id as the provider names it.")
    base_url = models.URLField(
        blank=True,
        help_text="OpenAI-compatible: API root, e.g. https://api.openai.com/v1 (GapGPT: optional).",
    )
    api_key_encrypted = models.TextField(blank=True, editable=False)
    api_key_hint = models.CharField(max_length=8, blank=True, editable=False)
    countries = models.JSONField(
        default=list, blank=True,
        help_text='ISO country codes this provider may serve, e.g. ["AE", "TR"]; ["*"] for all.',
    )
    priority = models.PositiveSmallIntegerField(default=100, help_text="Lower is tried first.")
    is_active = models.BooleanField(default=True)
    # Free-form per-provider tuning, e.g. {"effort": "high"} for Claude or
    # {"json_mode": "object"} for an OpenAI-compatible API without json_schema.
    options = models.JSONField(default=dict, blank=True)
    timeout_seconds = models.PositiveSmallIntegerField(default=180)
    # What one image costs the platform (for its own accounting only).
    cost_per_image = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    cost_currency = models.CharField(max_length=10, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "ai_provider"
        ordering = ["priority", "created_at"]

    def __str__(self) -> str:
        return f"{self.name} ({self.model})"

    def serves(self, country_code: str) -> bool:
        codes = {str(c).strip().upper() for c in (self.countries or [])}
        return ALL_COUNTRIES in codes or bool(country_code and country_code.upper() in codes)

    def set_api_key(self, value: str) -> None:
        from ai import secrets

        self.api_key_encrypted = secrets.encrypt(value)
        self.api_key_hint = secrets.hint(value)

    def api_key(self) -> str:
        from ai import secrets

        return secrets.decrypt(self.api_key_encrypted)
