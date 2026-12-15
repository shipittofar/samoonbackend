from django.utils import timezone
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers

from core.utils.timezones import branch_zone_field
from reservations.models import Reservation, ReservationStatus
from reservations.services.rules import LIMITS
from reservations.services.slots import branch_zone, longest_end
from reservations.services.tables import table_rows


class CreateReservationRequestSerializer(serializers.Serializer):
    branch_id = serializers.UUIDField()
    guest_name = serializers.CharField(max_length=255)
    guest_phone = serializers.CharField(max_length=32)
    party_size = serializers.IntegerField(min_value=1)
    # Either the branch's local date and time (what the booking form shows) or
    # an exact moment.
    date = serializers.DateField(required=False)
    time = serializers.TimeField(required=False)
    reserved_at = serializers.DateTimeField(required=False)
    notes = serializers.CharField(required=False, allow_blank=True, default="", max_length=1000)
    # A table the guest chose from the free ones; left out: the best free one.
    table_id = serializers.UUIDField(required=False, allow_null=True)

    def validate(self, attrs):
        if not attrs.get("reserved_at") and not (attrs.get("date") and attrs.get("time")):
            raise serializers.ValidationError({"time": "Choose a date and time."})
        return attrs


class AvailableSlotsQuerySerializer(serializers.Serializer):
    branch_id = serializers.UUIDField()
    date = serializers.DateField()
    guests = serializers.IntegerField(min_value=1, required=False, default=1)
    # 1: every time of the day with its status, not only the free ones.
    detail = serializers.BooleanField(required=False, default=False)


class AvailableTablesQuerySerializer(serializers.Serializer):
    branch_id = serializers.UUIDField()
    date = serializers.DateField()
    time = serializers.TimeField()
    guests = serializers.IntegerField(min_value=1)


class ChangeSlotsQuerySerializer(serializers.Serializer):
    """Free times for one's own reservation."""

    date = serializers.DateField()
    guests = serializers.IntegerField(min_value=1)


class ChangeTablesQuerySerializer(ChangeSlotsQuerySerializer):
    """Free tables at one time for one's own reservation."""

    time = serializers.TimeField()


class AvailableTableSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    code = serializers.CharField()
    name = serializers.CharField()
    kind = serializers.CharField()
    seats = serializers.IntegerField()
    tags = serializers.ListField(child=serializers.CharField())
    floor_name = serializers.CharField(source="floor.name")
    area_name = serializers.SerializerMethodField()

    def get_area_name(self, obj) -> str:
        return obj.area.name if obj.area_id else ""


class ReservationTableSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    code = serializers.CharField()
    name = serializers.CharField()
    seats = serializers.IntegerField()
    floor_name = serializers.CharField()
    area_name = serializers.CharField()


class ConsoleTableOptionSerializer(ReservationTableSerializer):
    kind = serializers.CharField()
    min_party = serializers.IntegerField()
    max_party = serializers.IntegerField()
    bookable = serializers.BooleanField()
    floor_id = serializers.UUIDField()
    suits = serializers.BooleanField(help_text="The party size is within its min_party..max_party.")
    free = serializers.BooleanField(help_text="No other reservation holds it during this one.")
    selected = serializers.BooleanField(help_text="This reservation holds it.")


class SetReservationTablesRequestSerializer(serializers.Serializer):
    table_ids = serializers.ListField(child=serializers.UUIDField(), allow_empty=True, max_length=20)


class WalkInRequestSerializer(serializers.Serializer):
    table_ids = serializers.ListField(child=serializers.UUIDField(), min_length=1, max_length=20)
    party_size = serializers.IntegerField(min_value=1, max_value=500)
    guest_name = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    guest_phone = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    notes = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")


class ChangeReservationRequestSerializer(serializers.Serializer):
    # The branch's local day and time; each one left out stays as it is.
    date = serializers.DateField(required=False)
    time = serializers.TimeField(required=False)
    party_size = serializers.IntegerField(min_value=1, required=False)
    # A table from the free ones; null: any free table that suits the party.
    table_id = serializers.UUIDField(required=False, allow_null=True)
    notes = serializers.CharField(required=False, allow_blank=True, max_length=1000)

    def validate(self, attrs):
        if not attrs:
            raise serializers.ValidationError("Nothing to change.")
        return attrs


class ConsoleReservationsQuerySerializer(serializers.Serializer):
    branch_id = serializers.UUIDField(required=False)
    # One day, or a range of days (both ends included; either may be left open).
    date = serializers.DateField(required=False)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    status = serializers.ChoiceField(choices=ReservationStatus.choices, required=False)
    search = serializers.CharField(required=False, allow_blank=True, max_length=100)
    customer = serializers.UUIDField(required=False)  # one person's reservations, latest first

    def validate(self, attrs):
        start, end = attrs.get("date_from"), attrs.get("date_to")
        if start and end and end < start:
            raise serializers.ValidationError({"date_to": "Must not be before date_from."})
        return attrs


class UpdateReservationStatusRequestSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=ReservationStatus.choices)


class ReservationResponseSerializer(serializers.ModelSerializer):
    branch_name = serializers.CharField(source="branch.name", read_only=True)
    business_name = serializers.CharField(source="branch.tenant.name", read_only=True)
    can_cancel = serializers.SerializerMethodField()
    # In the branch's own time zone, so guest and business read the same hour.
    local_date = serializers.SerializerMethodField()
    local_time = serializers.SerializerMethodField()
    local_end_time = serializers.SerializerMethodField()
    confirmation_code = serializers.SerializerMethodField()
    tenant_id = serializers.UUIDField(source="branch.tenant_id", read_only=True)
    branch_id = serializers.UUIDField(source="branch.id", read_only=True)
    tables = serializers.SerializerMethodField()
    can_edit = serializers.SerializerMethodField()
    time_zone = branch_zone_field()

    class Meta:
        model = Reservation
        fields = [
            "id",
            "tenant_id",
            "branch_id",
            "branch_name",
            "time_zone",
            "business_name",
            "guest_name",
            "guest_phone",
            "party_size",
            "reserved_at",
            "local_date",
            "local_time",
            "local_end_time",
            "duration_minutes",
            "ends_at",
            "confirmation_code",
            "notes",
            "status",
            "source",
            "tables",
            "can_cancel",
            "can_edit",
            "created_at",
            "updated_at",
        ]

    @staticmethod
    def _local(obj):
        return obj.reserved_at.astimezone(branch_zone(obj.branch))

    def get_local_date(self, obj) -> str:
        return self._local(obj).strftime("%Y-%m-%d")

    def get_local_time(self, obj) -> str:
        return self._local(obj).strftime("%H:%M")

    def get_local_end_time(self, obj) -> str:
        return obj.ends_at.astimezone(branch_zone(obj.branch)).strftime("%H:%M")

    def get_confirmation_code(self, obj) -> str:
        """Short code to quote at the door."""
        return obj.id.hex[:8].upper()

    def get_can_cancel(self, obj) -> bool:
        """The customer may still call it off: not handled yet and not in the past."""
        return (
            obj.status in (ReservationStatus.PENDING, ReservationStatus.CONFIRMED)
            and obj.reserved_at > timezone.now()
        )


    @extend_schema_field(ReservationTableSerializer(many=True))
    def get_tables(self, obj) -> list[dict]:
        """The floor plan tables it holds; empty when the branch has none."""
        return ReservationTableSerializer(table_rows(obj), many=True).data

    def get_can_edit(self, obj) -> bool:
        """The customer may still change its time, guests or table."""
        return self.get_can_cancel(obj) and obj.branch.reservations_enabled


class ConsoleReservationResponseSerializer(ReservationResponseSerializer):
    customer_id = serializers.UUIDField(read_only=True, allow_null=True)

    class Meta(ReservationResponseSerializer.Meta):
        fields = [*ReservationResponseSerializer.Meta.fields, "customer_id"]


class ConsoleReservationDetailSerializer(ConsoleReservationResponseSerializer):
    # How long it could run at most before the branch is full (staff editor).
    max_duration_minutes = serializers.SerializerMethodField()

    class Meta(ConsoleReservationResponseSerializer.Meta):
        fields = [*ConsoleReservationResponseSerializer.Meta.fields, "max_duration_minutes"]

    def get_max_duration_minutes(self, obj) -> int:
        free = int((longest_end(obj) - obj.reserved_at).total_seconds() // 60)
        return max(free, obj.duration_minutes)


class UpdateReservationDurationRequestSerializer(serializers.Serializer):
    duration_minutes = serializers.IntegerField(
        min_value=LIMITS["duration_minutes"][0], max_value=LIMITS["duration_minutes"][1]
    )


class RescheduleReservationRequestSerializer(serializers.Serializer):
    # The branch's local time; the day defaults to the reservation's own day.
    time = serializers.TimeField()
    date = serializers.DateField(required=False)


class PendingCountResponseSerializer(serializers.Serializer):
    count = serializers.IntegerField()


# ── Waitlist ─────────────────────────────────────────────────────────────────


class JoinWaitlistRequestSerializer(serializers.Serializer):
    branch_id = serializers.UUIDField()
    # The branch's local day and a time of it that is full.
    date = serializers.DateField()
    time = serializers.TimeField()
    party_size = serializers.IntegerField(min_value=1, max_value=500)
    guest_name = serializers.CharField(max_length=255)
    guest_phone = serializers.CharField(max_length=32)
    notes = serializers.CharField(required=False, allow_blank=True, default="", max_length=1000)


class AddWaitlistWalkInRequestSerializer(serializers.Serializer):
    party_size = serializers.IntegerField(min_value=1, max_value=500)
    guest_name = serializers.CharField(max_length=255, required=False, allow_blank=True, default="")
    guest_phone = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    notes = serializers.CharField(max_length=1000, required=False, allow_blank=True, default="")


class CallWaitlistRequestSerializer(serializers.Serializer):
    table_id = serializers.UUIDField(required=False, allow_null=True)


class SeatWaitlistRequestSerializer(serializers.Serializer):
    table_ids = serializers.ListField(child=serializers.UUIDField(), min_length=1, max_length=20)


class BookWaitlistRequestSerializer(serializers.Serializer):
    table_id = serializers.UUIDField()


class WaitlistQuerySerializer(serializers.Serializer):
    # The branch's local day; default today.
    date = serializers.DateField(required=False)


class WaitlistTableSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    code = serializers.CharField()
    seats = serializers.IntegerField()
    bookable = serializers.BooleanField()


class WaitlistEntrySerializer(serializers.Serializer):
    id = serializers.UUIDField()
    branch_id = serializers.UUIDField()
    source = serializers.CharField()
    status = serializers.CharField()
    date = serializers.DateField(source="day")
    wanted_at = serializers.DateTimeField(allow_null=True)
    wanted_time = serializers.SerializerMethodField(help_text="The wanted time in the branch's zone (HH:MM), or null.")
    party_size = serializers.IntegerField()
    guest_name = serializers.CharField()
    guest_phone = serializers.CharField()
    notes = serializers.CharField()
    created_at = serializers.DateTimeField()
    called_at = serializers.DateTimeField(allow_null=True)
    called_table_code = serializers.SerializerMethodField()
    reservation_id = serializers.UUIDField(allow_null=True)

    def get_wanted_time(self, obj) -> str | None:
        if obj.wanted_at is None:
            return None
        return obj.wanted_at.astimezone(branch_zone(obj.branch)).strftime("%H:%M")

    def get_called_table_code(self, obj) -> str:
        return obj.called_table.code if obj.called_table_id else ""


class MyWaitlistEntrySerializer(WaitlistEntrySerializer):
    branch_name = serializers.CharField(source="branch.name")
    position = serializers.SerializerMethodField(help_text="1 for the first in line.")

    def get_position(self, obj) -> int:
        from reservations.services.waitlist import position

        return position(obj)


class ConsoleWaitlistEntrySerializer(serializers.Serializer):
    """An entry with the tables that fit it (best first)."""

    def to_representation(self, row):
        return {
            **WaitlistEntrySerializer(row["entry"]).data,
            "fits": WaitlistTableSerializer(row["fits"], many=True).data,
        }
