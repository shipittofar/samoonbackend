"""A branch's floor plan: a top view of each floor with its tables, seats and
fixed things (doors, windows, toilets, walls...).

One plan per branch. It is saved whole: the console sends the full layout and
the server keeps every row whose id it already knows, so a table keeps its id
(and later its reservations and QR code) across edits. ``version`` goes up on
every save, and a save must name the version it was made from, so two people
editing at once can't overwrite each other unseen.

Positions and sizes are whole centimetres; ``x``/``y`` are the centre of a
shape, measured from the floor's top-left corner, and ``rotation`` turns it
clockwise around that centre.
"""
import uuid

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower


class FloorPlan(models.Model):
    branch = models.OneToOneField("tenants.Branch", on_delete=models.CASCADE, related_name="floor_plan")
    version = models.PositiveIntegerField(default=0)
    # The branch this layout was last copied from, if any.
    copied_from = models.ForeignKey(
        "tenants.Branch", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "floor_plan"

    def __str__(self):
        return f"Floor plan of {self.branch_id} (v{self.version})"


class Shape(models.Model):
    """What every drawn thing has: where it is and how big."""

    x = models.PositiveIntegerField()
    y = models.PositiveIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    rotation = models.PositiveSmallIntegerField(default=0)
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        abstract = True


class Floor(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    plan = models.ForeignKey(FloorPlan, on_delete=models.CASCADE, related_name="floors")
    name = models.CharField(max_length=60)
    # -1 basement, 0 ground floor, 1 first floor...
    level = models.SmallIntegerField(default=0)
    width_cm = models.PositiveIntegerField()
    height_cm = models.PositiveIntegerField()
    sort_order = models.PositiveIntegerField(default=0)
    # A picture under the drawing (the architect's plan, a photo from above)
    # to draw over. Placed in cm like everything else; staff see it faded.
    background = models.ImageField(upload_to="floor_plans/", null=True, blank=True, max_length=512)
    background_asset = models.ForeignKey(
        "uploads.UploadAsset", on_delete=models.SET_NULL, null=True, blank=True, related_name="+",
    )
    background_x = models.PositiveIntegerField(default=0)
    background_y = models.PositiveIntegerField(default=0)
    background_width = models.PositiveIntegerField(default=0)
    background_height = models.PositiveIntegerField(default=0)
    # 5..100 percent.
    background_opacity = models.PositiveSmallIntegerField(default=40)
    # Shown to guests and on the live floor too, not only in the editor.
    background_public = models.BooleanField(default=False)

    class Meta:
        db_table = "floor_plan_floor"
        ordering = ["sort_order", "level"]

    def __str__(self):
        return self.name


class Area(models.Model):
    """A named part of a floor (main hall, terrace, VIP), drawn as a rectangle."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    floor = models.ForeignKey(Floor, on_delete=models.CASCADE, related_name="areas")
    name = models.CharField(max_length=60)
    color = models.CharField(max_length=7, blank=True, default="")
    x = models.PositiveIntegerField()
    y = models.PositiveIntegerField()
    width = models.PositiveIntegerField()
    height = models.PositiveIntegerField()
    sort_order = models.PositiveIntegerField(default=0)

    class Meta:
        db_table = "floor_plan_area"
        ordering = ["sort_order"]

    def __str__(self):
        return self.name


class TableKind(models.TextChoices):
    TABLE = "table", "Table"
    # One bookable place on its own: a bar stool, a counter seat.
    SEAT = "seat", "Seat"


class TableShape(models.TextChoices):
    ROUND = "round", "Round"
    SQUARE = "square", "Square"
    RECTANGLE = "rectangle", "Rectangle"
    OVAL = "oval", "Oval"


class TableTag(models.TextChoices):
    """What a guest may ask for; a table can have several."""

    WINDOW = "window", "By the window"
    OUTDOOR = "outdoor", "Outdoor"
    QUIET = "quiet", "Quiet"
    ACCESSIBLE = "accessible", "Wheelchair accessible"
    SOFA = "sofa", "Sofa"
    PRIVATE = "private", "Private"
    VIEW = "view", "View"
    SMOKING = "smoking", "Smoking"


class Table(Shape):
    """A table with its chairs (``seats``), or a single seat (kind seat)."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    # Kept next to floor so a code is unique in the whole branch.
    plan = models.ForeignKey(FloorPlan, on_delete=models.CASCADE, related_name="tables")
    floor = models.ForeignKey(Floor, on_delete=models.CASCADE, related_name="tables")
    area = models.ForeignKey(Area, on_delete=models.SET_NULL, null=True, blank=True, related_name="tables")
    kind = models.CharField(max_length=10, choices=TableKind.choices, default=TableKind.TABLE)
    shape = models.CharField(max_length=10, choices=TableShape.choices, default=TableShape.SQUARE)
    # Printed on the table and its QR code, e.g. "A-01".
    code = models.CharField(max_length=16)
    name = models.CharField(max_length=60, blank=True, default="")
    seats = models.PositiveSmallIntegerField()
    # The party sizes it is offered for; max may be above seats (extra chairs).
    min_party = models.PositiveSmallIntegerField(default=1)
    max_party = models.PositiveSmallIntegerField()
    # Off: shown on the plan, kept for walk-ins, never offered online.
    bookable = models.BooleanField(default=True)
    tags = models.JSONField(default=list, blank=True)

    class Meta:
        db_table = "floor_plan_table"
        ordering = ["sort_order"]
        constraints = [
            models.UniqueConstraint(Lower("code"), "plan", name="floor_plan_table_unique_code"),
            models.CheckConstraint(
                condition=models.Q(min_party__lte=models.F("max_party")), name="floor_plan_table_party_range"
            ),
        ]
        indexes = [models.Index(fields=["plan", "bookable"])]

    def __str__(self):
        return self.code


class FixtureKind(models.TextChoices):
    ENTRANCE = "entrance", "Entrance"
    DOOR = "door", "Door"
    EMERGENCY_EXIT = "emergency_exit", "Emergency exit"
    WINDOW = "window", "Window"
    WALL = "wall", "Wall"
    PARTITION = "partition", "Partition"
    COLUMN = "column", "Column"
    STAIRS = "stairs", "Stairs"
    ELEVATOR = "elevator", "Elevator"
    WC = "wc", "Toilet"
    KITCHEN = "kitchen", "Kitchen"
    BAR = "bar", "Bar counter"
    CASHIER = "cashier", "Cashier"
    STAGE = "stage", "Stage"
    PLANT = "plant", "Plant"
    OTHER = "other", "Other"


class Fixture(Shape):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    floor = models.ForeignKey(Floor, on_delete=models.CASCADE, related_name="fixtures")
    kind = models.CharField(max_length=20, choices=FixtureKind.choices)
    label = models.CharField(max_length=60, blank=True, default="")

    class Meta:
        db_table = "floor_plan_fixture"
        ordering = ["sort_order"]

    def __str__(self):
        return self.label or self.kind
