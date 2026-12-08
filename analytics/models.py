"""Daily order totals per branch, worked out ahead of time by Celery.

The console analytics page reads these for whole days that are at least two
days old, and counts the rest (the first part-day of the period, yesterday
and today) straight from orders. See ``analytics.stats``.

A day is counted in the branch's own time zone, stored with the row: when a
branch changes its time zone, old rows stop matching and are not used until
the nightly job counts them again.
"""
from django.db import models


class BranchDayStats(models.Model):
    branch = models.ForeignKey("tenants.Branch", on_delete=models.CASCADE, related_name="+")
    day = models.DateField()
    time_zone = models.CharField(max_length=64)
    # Orders that were not cancelled.
    revenue = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    orders = models.PositiveIntegerField(default=0)
    # Every order of the day by status, cancelled included: {"completed": 4, …}
    status_counts = models.JSONField(default=dict)
    computed_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["branch", "day"], name="analytics_branch_day_unique")]

    def __str__(self):
        return f"{self.branch_id} {self.day}"


class ItemDayStats(models.Model):
    """What one menu item sold on one day (orders that were not cancelled)."""

    branch = models.ForeignKey("tenants.Branch", on_delete=models.CASCADE, related_name="+")
    day = models.DateField()
    menu_item = models.ForeignKey("menu.MenuItem", on_delete=models.CASCADE, related_name="+")
    quantity = models.PositiveIntegerField(default=0)
    revenue = models.DecimalField(max_digits=14, decimal_places=2, default=0)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["branch", "day", "menu_item"], name="analytics_item_day_unique"),
        ]
        indexes = [models.Index(fields=["branch", "day"], name="analytics_item_day_idx")]
