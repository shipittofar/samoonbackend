"""Promotions in the frontend's shape (PromotionRule in src/types): camelCase
fields, a nested ``schedule``, and snake_case ``created_at``/``updated_at``.
Fields with no value are left out, as the frontend's optional fields."""
from rest_framework import serializers

from promotions import services
from promotions.models import AMOUNT_TYPES, PERCENT_TYPES, Promotion, PromotionType

TIME_FORMATS = ["%H:%M", "%H:%M:%S"]


def _num(value):
    if value is None:
        return None
    return int(value) if value == value.to_integral_value() else float(value)


def promotion_out(p: Promotion) -> dict:
    schedule = {"startAt": p.start_at.isoformat().replace("+00:00", "Z")}
    if p.end_at:
        schedule["endAt"] = p.end_at.isoformat().replace("+00:00", "Z")
    if p.weekdays:
        schedule["weekdays"] = list(p.weekdays)
    if p.time_window_start:
        schedule["timeWindowStart"] = p.time_window_start.strftime("%H:%M")
    if p.time_window_end:
        schedule["timeWindowEnd"] = p.time_window_end.strftime("%H:%M")
    out = {
        "id": str(p.id),
        "name": p.name,
        "description": p.description,
        "type": p.type,
        "applicableItemIds": list(p.applicable_item_ids or []),
        "schedule": schedule,
        "active": p.active,
        "created_at": p.created_at.isoformat().replace("+00:00", "Z"),
        "updated_at": p.updated_at.isoformat().replace("+00:00", "Z"),
    }
    if p.discount_percent is not None:
        out["discountPercent"] = _num(p.discount_percent)
    if p.discount_amount is not None:
        out["discountAmount"] = _num(p.discount_amount)
    return out


class ScheduleSerializer(serializers.Serializer):
    startAt = serializers.DateTimeField()
    endAt = serializers.DateTimeField(required=False, allow_null=True)
    weekdays = serializers.ListField(
        child=serializers.IntegerField(min_value=1, max_value=7), required=False, allow_null=True, max_length=7
    )
    timeWindowStart = serializers.TimeField(required=False, allow_null=True, input_formats=TIME_FORMATS)
    timeWindowEnd = serializers.TimeField(required=False, allow_null=True, input_formats=TIME_FORMATS)

    def validate(self, attrs):
        if attrs.get("endAt") and attrs["endAt"] <= attrs["startAt"]:
            raise serializers.ValidationError({"endAt": "endAt must be after startAt."})
        start, end = attrs.get("timeWindowStart"), attrs.get("timeWindowEnd")
        if start and end and end <= start:
            raise serializers.ValidationError({"timeWindowEnd": "timeWindowEnd must be after timeWindowStart."})
        return attrs


class PromotionWriteSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=120)
    description = serializers.CharField(required=False, allow_blank=True, default="")
    type = serializers.ChoiceField(choices=PromotionType.choices)
    discountPercent = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=0, max_value=100, required=False, allow_null=True
    )
    discountAmount = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=0, required=False, allow_null=True
    )
    applicableItemIds = serializers.ListField(
        child=serializers.CharField(max_length=64), required=False, default=list, max_length=500
    )
    schedule = ScheduleSerializer()
    active = serializers.BooleanField(required=False, default=True)

    def validate_applicableItemIds(self, value):
        return services.check_item_ids(self.context["tenant"], value)

    def validate(self, attrs):
        p: Promotion | None = self.instance
        kind = attrs.get("type", p.type if p else None)
        percent = attrs["discountPercent"] if "discountPercent" in attrs else (p.discount_percent if p else None)
        amount = attrs["discountAmount"] if "discountAmount" in attrs else (p.discount_amount if p else None)
        if kind in PERCENT_TYPES:
            if not percent:
                raise serializers.ValidationError({"discountPercent": "A discount percent above 0 is required."})
        else:
            percent = None
        if kind in AMOUNT_TYPES:
            if not amount:
                raise serializers.ValidationError({"discountAmount": "A discount amount above 0 is required."})
        else:
            amount = None
        attrs["discountPercent"], attrs["discountAmount"] = percent, amount
        return attrs

    def save_to(self, promotion: Promotion) -> Promotion:
        data = self.validated_data
        simple = {"name": "name", "description": "description", "type": "type", "active": "active",
                  "applicableItemIds": "applicable_item_ids"}
        for key, field in simple.items():
            if key in data:
                setattr(promotion, field, data[key])
        promotion.discount_percent = data["discountPercent"]
        promotion.discount_amount = data["discountAmount"]
        if "schedule" in data:
            # The schedule is replaced as a whole, so a field left out is cleared.
            s = data["schedule"]
            promotion.start_at = s["startAt"]
            promotion.end_at = s.get("endAt")
            promotion.weekdays = sorted(set(s.get("weekdays") or []))
            promotion.time_window_start = s.get("timeWindowStart")
            promotion.time_window_end = s.get("timeWindowEnd")
        promotion.save()
        return promotion
