import uuid

from django.conf import settings
from django.db import models


class WaitlistSource(models.TextChoices):
    # Added by staff for guests at the door, to be seated as soon as a table frees up.
    WALK_IN = "walk_in", "Walk-in"
    # Joined by the guest online for a time that was full.
    ONLINE = "online", "Online"


class WaitlistStatus(models.TextChoices):
    WAITING = "waiting", "Waiting"
    # Staff told the guest a table is ready (walk-ins).
    CALLED = "called", "Called"
    # Seated at a table (walk-ins).
    SEATED = "seated", "Seated"
    # A table freed up at the time they wanted: booked for them by staff (online).
    BOOKED = "booked", "Booked"
    # Gave up, or taken off the list.
    LEFT = "left", "Left"
    # The day passed while still waiting.
    EXPIRED = "expired", "Expired"


ACTIVE_WAITLIST = (WaitlistStatus.WAITING, WaitlistStatus.CALLED)


class WaitlistEntry(models.Model):
    """Guests waiting for a table at a branch on one of its local days.

    Walk-ins wait now, in the order they were added. Online guests wait for
    the time they wanted (``wanted_at``), which was full when they joined.
    A table is never given to them without staff: staff call or seat walk-ins
    and book online guests when one frees up.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    branch = models.ForeignKey("tenants.Branch", on_delete=models.CASCADE, related_name="waitlist")
    customer = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="waitlist_entries"
    )
    source = models.CharField(max_length=10, choices=WaitlistSource.choices)
    # The branch's local day.
    day = models.DateField()
    # Online: the time they wanted; walk-ins: none (as soon as possible).
    wanted_at = models.DateTimeField(null=True, blank=True)
    party_size = models.PositiveIntegerField()
    guest_name = models.CharField(max_length=255, blank=True, default="")
    guest_phone = models.CharField(max_length=32, blank=True, default="")
    notes = models.TextField(blank=True, default="")
    status = models.CharField(max_length=10, choices=WaitlistStatus.choices, default=WaitlistStatus.WAITING)
    called_at = models.DateTimeField(null=True, blank=True)
    called_table = models.ForeignKey(
        "floorplans.Table", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # The reservation they got (seated or booked).
    reservation = models.OneToOneField(
        "reservations.Reservation", on_delete=models.SET_NULL, null=True, blank=True, related_name="waitlist_entry"
    )
    added_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "reservation_waitlist"
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["branch", "day", "status"], name="waitlist_branch_day_idx"),
            models.Index(fields=["customer", "status"], name="waitlist_customer_idx"),
        ]

    def __str__(self):
        return f"Waitlist {self.id} - {self.branch_id} {self.day} ({self.status})"
