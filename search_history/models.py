"""A signed-in customer's search history.

One row per thing searched (a place in Discover's "Where", or words typed in
a search box), with how many times it was used and when last. Lists show
the most used first. Guests keep theirs in a cookie on their own device; it
is merged in here when they sign in (search_history.api).
"""
from __future__ import annotations

from django.conf import settings
from django.db import models


class SearchKind(models.TextChoices):
    PLACE = "place", "Place"
    QUERY = "query", "Query"


class SearchHistoryEntry(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="search_history")
    kind = models.CharField(max_length=8, choices=SearchKind.choices)
    # Where it was searched: "where" (Discover's place picker), "discover", "menu".
    scope = models.CharField(max_length=16)
    # Normalized text: the same search typed differently is one row.
    key = models.CharField(max_length=120)
    label = models.CharField(max_length=120)
    count = models.PositiveIntegerField(default=1)
    last_used_at = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "search_history_entry"
        constraints = [
            models.UniqueConstraint(fields=["user", "kind", "scope", "key"], name="search_history_unique_entry"),
        ]
        indexes = [models.Index(fields=["user", "kind", "scope", "-count", "-last_used_at"], name="search_history_rank_idx")]

    def __str__(self) -> str:
        return f"{self.user_id} {self.kind}/{self.scope}: {self.label} ×{self.count}"
