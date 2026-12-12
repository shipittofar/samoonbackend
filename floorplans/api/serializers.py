from rest_framework import serializers

from floorplans.models import FixtureKind, TableKind, TableShape, TableTag
from floorplans.services.layout import LIMITS

SIZE_MIN, SIZE_MAX = LIMITS["shape_size"]
FLOOR_MIN, FLOOR_MAX = LIMITS["floor_size"]
PARTY_MIN, PARTY_MAX = LIMITS["party"]


def _position():
    return serializers.IntegerField(min_value=0, max_value=FLOOR_MAX)


def _size():
    return serializers.IntegerField(min_value=SIZE_MIN, max_value=SIZE_MAX)


class _ShapeIn(serializers.Serializer):
    # Leave out for a new one; the server then picks it.
    id = serializers.UUIDField(required=False)
    x = _position()
    y = _position()
    width = _size()
    height = _size()
    rotation = serializers.IntegerField(min_value=0, max_value=359, default=0)


class AreaIn(serializers.Serializer):
    id = serializers.UUIDField(required=False)
    name = serializers.CharField(max_length=60)
    color = serializers.RegexField(r"^(#[0-9a-fA-F]{6})?$", required=False, allow_blank=True, default="")
    x = _position()
    y = _position()
    width = _size()
    height = _size()


class TableIn(_ShapeIn):
    area_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    kind = serializers.ChoiceField(choices=TableKind.choices, default=TableKind.TABLE)
    shape = serializers.ChoiceField(choices=TableShape.choices, default=TableShape.SQUARE)
    # No spaces; "~" is kept for the server's own use while saving.
    code = serializers.RegexField(r"^(?!~)\S{1,16}$", max_length=16)
    name = serializers.CharField(max_length=60, required=False, allow_blank=True, default="")
    seats = serializers.IntegerField(min_value=LIMITS["seats"][0], max_value=LIMITS["seats"][1])
    min_party = serializers.IntegerField(min_value=PARTY_MIN, max_value=PARTY_MAX, default=1)
    # Default: the number of seats.
    max_party = serializers.IntegerField(min_value=PARTY_MIN, max_value=PARTY_MAX, required=False)
    bookable = serializers.BooleanField(default=True)
    tags = serializers.ListField(
        child=serializers.ChoiceField(choices=TableTag.choices), required=False, default=list, max_length=len(TableTag)
    )

    def validate(self, attrs):
        if attrs["kind"] == TableKind.SEAT and attrs["seats"] != 1:
            raise serializers.ValidationError({"seats": "A single seat has one place."})
        attrs.setdefault("max_party", attrs["seats"])
        attrs["tags"] = list(dict.fromkeys(attrs["tags"]))
        return attrs


class FixtureIn(_ShapeIn):
    kind = serializers.ChoiceField(choices=FixtureKind.choices)
    label = serializers.CharField(max_length=60, required=False, allow_blank=True, default="")


class BackgroundIn(serializers.Serializer):
    """A floor's picture: an upload (purpose floor_plan_background) placed in cm."""

    asset_id = serializers.UUIDField()
    x = serializers.IntegerField(min_value=0, max_value=FLOOR_MAX)
    y = serializers.IntegerField(min_value=0, max_value=FLOOR_MAX)
    width = serializers.IntegerField(min_value=10, max_value=FLOOR_MAX)
    height = serializers.IntegerField(min_value=10, max_value=FLOOR_MAX)
    opacity = serializers.IntegerField(min_value=5, max_value=100, default=40)
    public = serializers.BooleanField(default=False)


class FloorIn(serializers.Serializer):
    id = serializers.UUIDField(required=False)
    name = serializers.CharField(max_length=60)
    level = serializers.IntegerField(min_value=LIMITS["level"][0], max_value=LIMITS["level"][1], default=0)
    width_cm = serializers.IntegerField(min_value=FLOOR_MIN, max_value=FLOOR_MAX)
    height_cm = serializers.IntegerField(min_value=FLOOR_MIN, max_value=FLOOR_MAX)
    areas = AreaIn(many=True, required=False)
    tables = TableIn(many=True, required=False)
    fixtures = FixtureIn(many=True, required=False)
    # Left out: the floor keeps its picture (none for a new floor); null: removed.
    background = BackgroundIn(required=False, allow_null=True)


class LayoutIn(serializers.Serializer):
    # The version the edit started from (0 for a branch without a plan).
    version = serializers.IntegerField(min_value=0)
    floors = FloorIn(many=True, max_length=LIMITS["floors"])


class CopyIn(serializers.Serializer):
    branch_ids = serializers.ListField(child=serializers.UUIDField(), min_length=1, max_length=200)
    # Needed when a target branch already has a layout.
    replace = serializers.BooleanField(default=False)


class PublicQuery(serializers.Serializer):
    guests = serializers.IntegerField(min_value=PARTY_MIN, max_value=PARTY_MAX, required=False)


class TimelineQuery(serializers.Serializer):
    # The branch's local day; default today.
    date = serializers.DateField(required=False)


class StatsQuery(serializers.Serializer):
    # The branch's local days, both included; or the last ``days`` up to
    # today; default the last 30.
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    days = serializers.IntegerField(required=False, min_value=1, max_value=92)

    def validate(self, attrs):
        first, last = attrs.get("date_from"), attrs.get("date_to")
        if first is not None and attrs.get("days") is not None:
            raise serializers.ValidationError("Give days or dates, not both.")
        if (first is None) != (last is None):
            raise serializers.ValidationError("Give both date_from and date_to, or neither.")
        if first is not None:
            from floorplans.services.stats import MAX_DAYS

            if last < first:
                raise serializers.ValidationError({"date_to": "On or after date_from."})
            if (last - first).days >= MAX_DAYS:
                raise serializers.ValidationError({"date_to": f"At most {MAX_DAYS} days."})
        return attrs
