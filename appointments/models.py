"""Appointments for service businesses (beauty salon, clinic).

A branch lists named providers (a stylist, a doctor, a chair); each does some
or all of the branch's bookable menu items (item_kind service/package) during
its own hours, or the branch's. An appointment is one service with one
provider at one time; the customer picks the provider or "anyone".
"""
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import models


class AppointmentStatus(models.TextChoices):
    PENDING = "pending", "Pending"
    CONFIRMED = "confirmed", "Confirmed"
    ARRIVED = "arrived", "Arrived"
    COMPLETED = "completed", "Completed"
    CANCELLED = "cancelled", "Cancelled"
    NO_SHOW = "no_show", "No show"


ACTIVE_STATUSES = (AppointmentStatus.PENDING, AppointmentStatus.CONFIRMED, AppointmentStatus.ARRIVED)


class BranchAppointmentSettings(models.Model):
    """A branch's booking switches; a branch without a row uses the defaults."""

    branch = models.OneToOneField("tenants.Branch", on_delete=models.CASCADE, related_name="appointment_settings")
    enabled = models.BooleanField(default=True)
    # The time is checked as free when booked, so confirming by hand is optional.
    auto_confirm = models.BooleanField(default=True)
    slot_minutes = models.PositiveSmallIntegerField(default=15)
    lead_minutes = models.PositiveIntegerField(default=30)
    max_days_ahead = models.PositiveIntegerField(default=30)
    # Minutes before the appointment the customer is reminded; 0 = none.
    reminder_minutes = models.PositiveIntegerField(default=60)
    updated_at = models.DateTimeField(auto_now=True)


class Provider(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    branch = models.ForeignKey("tenants.Branch", on_delete=models.CASCADE, related_name="appointment_providers")
    name = models.CharField(max_length=120)
    title = models.CharField(max_length=120, blank=True, default="")
    # Optional: the staff account of this person (they need not have one).
    staff_user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="appointment_providers"
    )
    # Empty = every bookable service of the branch.
    services = models.ManyToManyField("menu.MenuItem", blank=True, related_name="appointment_providers")
    is_active = models.BooleanField(default=True)
    sort_order = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["sort_order", "name"]
        indexes = [models.Index(fields=["branch", "is_active"])]

    def __str__(self):
        return self.name


class ProviderHours(models.Model):
    """A provider's own weekly hours; none at all = the branch's hours."""

    provider = models.ForeignKey(Provider, on_delete=models.CASCADE, related_name="hours")
    # 0 = Monday, like tenants.WorkingHour.
    day = models.PositiveSmallIntegerField()
    open_time = models.TimeField(null=True, blank=True)
    close_time = models.TimeField(null=True, blank=True)
    is_closed = models.BooleanField(default=False)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["provider", "day"], name="provider_hours_unique_day")]


class Appointment(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    branch = models.ForeignKey("tenants.Branch", on_delete=models.PROTECT, related_name="appointments")
    provider = models.ForeignKey(Provider, on_delete=models.PROTECT, related_name="appointments")
    service = models.ForeignKey("menu.MenuItem", on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    # Snapshot when booked, so editing the menu never changes a booking.
    service_name = models.CharField(max_length=255)
    price = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    currency = models.CharField(max_length=10, blank=True, default="")
    duration_minutes = models.PositiveIntegerField()
    starts_at = models.DateTimeField()
    # starts_at + duration_minutes, kept by save() for overlap queries.
    ends_at = models.DateTimeField(editable=False)
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="appointments"
    )
    guest_name = models.CharField(max_length=255)
    guest_phone = models.CharField(max_length=32)
    notes = models.TextField(blank=True, default="")
    status = models.CharField(max_length=20, choices=AppointmentStatus.choices, default=AppointmentStatus.PENDING)
    reminder_sent_at = models.DateTimeField(null=True, blank=True, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-starts_at"]
        indexes = [
            models.Index(fields=["provider", "starts_at"]),
            models.Index(fields=["branch", "starts_at"]),
            models.Index(fields=["customer"]),
            models.Index(fields=["status"]),
        ]

    def save(self, *args, update_fields=None, **kwargs):
        self.ends_at = self.starts_at + timedelta(minutes=self.duration_minutes)
        if update_fields is not None and {"starts_at", "duration_minutes"} & set(update_fields):
            update_fields = {*update_fields, "ends_at"}
        super().save(*args, update_fields=update_fields, **kwargs)

    def __str__(self):
        return f"Appointment {self.id} ({self.status})"
