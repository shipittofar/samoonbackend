from django.utils import timezone
from rest_framework import serializers

from core.utils.timezones import branch_zone_field
from appointments.models import Appointment, AppointmentStatus, BranchAppointmentSettings, Provider
from appointments.services.bll import CUSTOMER_CHANGEABLE
from menu.services.item_kind import duration_of
from reservations.services.slots import branch_zone


class AvailableTimesQuerySerializer(serializers.Serializer):
    branch_id = serializers.UUIDField()
    service_id = serializers.UUIDField()
    date = serializers.DateField()
    provider_id = serializers.UUIDField(required=False)
    # Moving this appointment: its own time does not count as taken.
    exclude_id = serializers.UUIDField(required=False)


class CreateAppointmentSerializer(serializers.Serializer):
    branch_id = serializers.UUIDField()
    service_id = serializers.UUIDField()
    # Omitted / null = anyone free.
    provider_id = serializers.UUIDField(required=False, allow_null=True)
    date = serializers.DateField()
    time = serializers.TimeField()
    guest_name = serializers.CharField(max_length=255)
    guest_phone = serializers.CharField(max_length=32)
    notes = serializers.CharField(required=False, allow_blank=True, default="", max_length=1000)


class RescheduleAppointmentSerializer(serializers.Serializer):
    time = serializers.TimeField()
    date = serializers.DateField(required=False)


class AppointmentStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=AppointmentStatus.choices)


class ConsoleListQuerySerializer(serializers.Serializer):
    branch_id = serializers.UUIDField(required=False)
    provider_id = serializers.UUIDField(required=False)
    date = serializers.DateField(required=False)
    status = serializers.ChoiceField(choices=AppointmentStatus.choices, required=False)
    # Only the appointments of the providers linked to my staff account.
    mine = serializers.BooleanField(required=False, default=False)


class HoursRowSerializer(serializers.Serializer):
    day = serializers.IntegerField(min_value=0, max_value=6)
    open_time = serializers.TimeField(required=False, allow_null=True)
    close_time = serializers.TimeField(required=False, allow_null=True)
    is_closed = serializers.BooleanField(default=False)

    def validate(self, attrs):
        if not attrs["is_closed"] and (attrs.get("open_time") is None or attrs.get("close_time") is None):
            raise serializers.ValidationError("Give opening and closing times, or mark the day closed.")
        return attrs


class ProviderWriteSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    title = serializers.CharField(max_length=120, required=False, allow_blank=True)
    staff_user_id = serializers.UUIDField(required=False, allow_null=True)
    service_ids = serializers.ListField(child=serializers.UUIDField(), required=False, max_length=500)
    hours = HoursRowSerializer(many=True, required=False, max_length=7)
    is_active = serializers.BooleanField(required=False)
    sort_order = serializers.IntegerField(required=False, min_value=0)

    def validate_hours(self, rows):
        days = [r["day"] for r in rows]
        if len(days) != len(set(days)):
            raise serializers.ValidationError("Each day once.")
        return rows


class SettingsSerializer(serializers.ModelSerializer):
    slot_minutes = serializers.IntegerField(min_value=5, max_value=120)
    lead_minutes = serializers.IntegerField(min_value=0, max_value=7 * 24 * 60)
    max_days_ahead = serializers.IntegerField(min_value=0, max_value=365)
    reminder_minutes = serializers.IntegerField(min_value=0, max_value=24 * 60)

    class Meta:
        model = BranchAppointmentSettings
        fields = ["enabled", "auto_confirm", "slot_minutes", "lead_minutes", "max_days_ahead", "reminder_minutes"]


class HoursOutSerializer(serializers.Serializer):
    day = serializers.IntegerField()
    open_time = serializers.TimeField(format="%H:%M", allow_null=True)
    close_time = serializers.TimeField(format="%H:%M", allow_null=True)
    is_closed = serializers.BooleanField()


class ProviderSerializer(serializers.ModelSerializer):
    service_ids = serializers.SerializerMethodField()
    hours = HoursOutSerializer(many=True)

    class Meta:
        model = Provider
        fields = ["id", "name", "title", "staff_user_id", "service_ids", "hours", "is_active", "sort_order"]

    def get_service_ids(self, obj):
        return [str(s.id) for s in obj.services.all()]


class PublicProviderSerializer(serializers.ModelSerializer):
    service_ids = serializers.SerializerMethodField()

    class Meta:
        model = Provider
        fields = ["id", "name", "title", "service_ids"]

    def get_service_ids(self, obj):
        return [str(s.id) for s in obj.services.all()]


def service_out(item, currency: str) -> dict:
    from appointments.services.bll import _item_price

    return {
        "id": str(item.id),
        "name": item.name,
        "description": item.description or "",
        "category": item.category.name if item.category_id else "",
        "price": str(_item_price(item)),
        "price_is_starting": bool((item.attributes or {}).get("price_is_starting")),
        "currency": currency,
        "duration_minutes": duration_of(item),
        "image": item.image.url if item.image else "",
        "available": item.available,
    }


class AppointmentSerializer(serializers.ModelSerializer):
    """In the branch's own time zone, so customer and business read the same hour."""

    tenant_id = serializers.UUIDField(source="branch.tenant_id", read_only=True)
    branch_id = serializers.UUIDField(source="branch.id", read_only=True)
    branch_name = serializers.CharField(source="branch.name", read_only=True)
    business_name = serializers.CharField(source="branch.tenant.name", read_only=True)
    provider_id = serializers.UUIDField(source="provider.id", read_only=True)
    provider_name = serializers.CharField(source="provider.name", read_only=True)
    service_id = serializers.UUIDField(allow_null=True, read_only=True)
    local_date = serializers.SerializerMethodField()
    local_time = serializers.SerializerMethodField()
    local_end_time = serializers.SerializerMethodField()
    code = serializers.SerializerMethodField()
    can_change = serializers.SerializerMethodField()
    time_zone = branch_zone_field()

    class Meta:
        model = Appointment
        fields = [
            "id", "code", "tenant_id", "branch_id", "branch_name", "time_zone", "business_name", "provider_id", "provider_name",
            "service_id", "service_name", "price", "currency", "duration_minutes", "starts_at", "ends_at",
            "local_date", "local_time", "local_end_time", "guest_name", "guest_phone", "notes", "status",
            "can_change", "created_at",
        ]

    def _local(self, obj, value):
        return value.astimezone(branch_zone(obj.branch))

    def get_local_date(self, obj):
        return self._local(obj, obj.starts_at).date().isoformat()

    def get_local_time(self, obj):
        return self._local(obj, obj.starts_at).strftime("%H:%M")

    def get_local_end_time(self, obj):
        return self._local(obj, obj.ends_at).strftime("%H:%M")

    def get_code(self, obj):
        return str(obj.id).replace("-", "")[:8].upper()

    def get_can_change(self, obj):
        return obj.status in CUSTOMER_CHANGEABLE and obj.starts_at > timezone.now()
