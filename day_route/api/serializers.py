from django.utils import timezone
from rest_framework import serializers

from day_route.models import LEAD_CHOICES, BookingKind
from day_route.services import zone

MAX_STOPS = 20
MAX_BOOKINGS = 10
# Minutes past the route day's midnight; a route may run into the night.
MAX_MINUTES = 2 * 24 * 60


class BookingSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=BookingKind.choices)
    id = serializers.UUIDField()


class StopSerializer(serializers.Serializer):
    task_id = serializers.RegexField(r"^[\w-]{1,64}$")
    place = serializers.CharField(max_length=150, trim_whitespace=True)
    branch_id = serializers.UUIDField(required=False, allow_null=True)
    arrive_min = serializers.IntegerField(min_value=0, max_value=MAX_MINUTES)
    leave_min = serializers.IntegerField(min_value=0, max_value=MAX_MINUTES)
    travel_min = serializers.IntegerField(min_value=0, max_value=600)
    bookings = BookingSerializer(many=True, required=False, max_length=MAX_BOOKINGS)


class RouteSerializer(serializers.Serializer):
    day = serializers.DateField()
    tz = serializers.CharField(max_length=64)
    lead_minutes = serializers.ChoiceField(choices=LEAD_CHOICES)
    stops = StopSerializer(many=True, max_length=MAX_STOPS)

    def validate_tz(self, value):
        if zone(value) is None:
            raise serializers.ValidationError("Unknown time zone.")
        return value

    def validate(self, attrs):
        # Today in the customer's own zone (a day either side for clocks off by a little).
        today = timezone.now().astimezone(zone(attrs["tz"])).date()
        if abs((attrs["day"] - today).days) > 1:
            raise serializers.ValidationError({"day": "Only today's route."})
        ids = [s["task_id"] for s in attrs["stops"]]
        if len(ids) != len(set(ids)):
            raise serializers.ValidationError({"stops": "A stop appears twice."})
        return attrs


def route_out(route) -> dict:
    return {
        "day": route.day.isoformat(),
        "lead_minutes": route.lead_minutes,
        "stops": route.stops.count(),
        "expires_at": route.expires_at.isoformat(),
    }

