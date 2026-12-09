"""A light copy of a customer's day route, kept only while they are on it.

Saved when the customer presses "start route" and on every change after
that (a stop done, a booking made or moved); deleted when they end the route
or the day is over. It holds the remaining stops with their planned times and
the customer's own bookings at them, never a location. The minute task in
day_route.tasks reads it to send "time to go" and "you may be late" alerts,
and a ready order on it becomes a route alert instead of the usual one.
"""
import uuid

from django.conf import settings
from django.db import models

LEAD_CHOICES = (5, 10, 15)
DEFAULT_LEAD = 10


class DayRoute(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="day_route")
    day = models.DateField()
    # The customer's own time zone (IANA), for the times in the alerts.
    tz = models.CharField(max_length=64)
    # How long before the planned time to leave the "time to go" alert comes.
    lead_minutes = models.PositiveSmallIntegerField(default=DEFAULT_LEAD)
    # When the planned times were worked out: a reminder already due by then
    # is not sent (the customer is looking at the route right now).
    planned_from = models.DateTimeField()
    # The end of the route's day; the minute task deletes it after that.
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user_id} {self.day}"


class DayRouteStop(models.Model):
    """A stop not yet done, in route order (position 0 is the next one)."""

    route = models.ForeignKey(DayRoute, on_delete=models.CASCADE, related_name="stops")
    position = models.PositiveSmallIntegerField()
    task_id = models.CharField(max_length=64)
    place = models.CharField(max_length=150)
    branch = models.ForeignKey("tenants.Branch", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    arrive_at = models.DateTimeField()
    # The latest time to set off from the stop before and still start here on time.
    leave_at = models.DateTimeField(db_index=True)
    travel_min = models.PositiveSmallIntegerField(default=0)
    # The leave time a "time to go" alert was sent for, and the booked time a
    # "you may be late" alert was sent for: sent again only when it moved.
    go_sent_for = models.DateTimeField(null=True, blank=True)
    late_sent_for = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["position"]
        constraints = [models.UniqueConstraint(fields=["route", "task_id"], name="uniq_day_route_stop")]

    def __str__(self):
        return f"{self.route_id} {self.position} {self.place}"


class BookingKind(models.TextChoices):
    ORDER = "order", "Order"
    RESERVATION = "reservation", "Reservation"
    APPOINTMENT = "appointment", "Appointment"


class DayRouteBooking(models.Model):
    """One of the customer's own orders, tables or appointments at a stop."""

    stop = models.ForeignKey(DayRouteStop, on_delete=models.CASCADE, related_name="bookings")
    kind = models.CharField(max_length=12, choices=BookingKind.choices)
    object_id = models.UUIDField(db_index=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["stop", "kind", "object_id"], name="uniq_day_route_booking")]

    def __str__(self):
        return f"{self.kind} {self.object_id}"
