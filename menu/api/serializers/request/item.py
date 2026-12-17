from rest_framework import serializers

from menu.services.item_kind import ITEM_KINDS, clean_attributes
from menu.utils.ingredients import clean_ingredients


class _KindFields(serializers.Serializer):
    item_kind = serializers.ChoiceField(choices=ITEM_KINDS, required=False)
    # JSONField: multipart forms send it as a JSON string.
    attributes = serializers.JSONField(required=False)
    # ["Beef", "Cheese"]; not sent = unchanged, [] = none.
    ingredients = serializers.JSONField(required=False)

    def validate_ingredients(self, value):
        return clean_ingredients(value)

    def validate_attributes(self, value):
        try:
            return clean_attributes(value)
        except ValueError as exc:
            raise serializers.ValidationError(str(exc))


# insert one obj
class MenuItemInputSerializer(_KindFields):
    branch_id = serializers.UUIDField()
    category_id = serializers.UUIDField()
    name = serializers.CharField(max_length=255)
    description = serializers.CharField(default="", allow_blank=True)
    price = serializers.DecimalField(max_digits=10, decimal_places=2)
    # Optional prices in other currencies, e.g. {"USD": "3.00"} (see currencies.services).
    # JSONField, not DictField: in a multipart form DictField returns {} when
    # the field is absent, which would erase the owner's prices on any update.
    prices = serializers.JSONField(required=False)
    discount = serializers.DecimalField(
        max_digits=5, decimal_places=2, default=0, min_value=0
    )
    image = serializers.ImageField(required=False, allow_null=True)
    image_asset_id = serializers.UUIDField(required=False, allow_null=True)
    calories = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    preparation_time = serializers.IntegerField(
        required=False, allow_null=True, min_value=0
    )
    is_active = serializers.BooleanField(default=True)
    available = serializers.BooleanField(default=True)
    is_popular = serializers.BooleanField(default=False)
    is_featured = serializers.BooleanField(default=False)
    tag_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False, default=list
    )


class MenuItemUpdateSerializer(_KindFields):
    name = serializers.CharField(max_length=255, required=False)
    description = serializers.CharField(allow_blank=True, required=False)
    price = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)
    # JSONField, not DictField: in a multipart form DictField returns {} when
    # the field is absent, which would erase the owner's prices on any update.
    prices = serializers.JSONField(required=False)
    discount = serializers.DecimalField(
        max_digits=5, decimal_places=2, required=False, min_value=0
    )
    image = serializers.ImageField(required=False, allow_null=True)
    image_asset_id = serializers.UUIDField(required=False, allow_null=True)
    calories = serializers.IntegerField(required=False, allow_null=True, min_value=0)
    preparation_time = serializers.IntegerField(
        required=False, allow_null=True, min_value=0
    )
    is_active = serializers.BooleanField(required=False)
    available = serializers.BooleanField(required=False)
    is_popular = serializers.BooleanField(required=False)
    is_featured = serializers.BooleanField(required=False)

    tag_ids = serializers.ListField(
        child=serializers.IntegerField(), required=False
    )
    extra_group_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False
    )


# insert bulk obj
class MenuItemBulkCreateInputSerializer(serializers.Serializer):
    items = MenuItemInputSerializer(many=True, allow_empty=False, max_length=500)


class ExtraInputSerializer(serializers.Serializer):
    branch_id = serializers.UUIDField()
    group_id = serializers.UUIDField(required=False, allow_null=True)
    name = serializers.CharField(max_length=255)
    description = serializers.CharField(
        max_length=2000, required=False, allow_blank=True, default=""
    )
    price = serializers.DecimalField(max_digits=10, decimal_places=2)
    available = serializers.BooleanField(default=True)
    order = serializers.IntegerField(default=0, min_value=0)


class ExtraUpdateSerializer(serializers.Serializer):
    group_id = serializers.UUIDField(required=False, allow_null=True)
    name = serializers.CharField(max_length=255, required=False)
    description = serializers.CharField(
        max_length=2000, required=False, allow_blank=True
    )
    price = serializers.DecimalField(max_digits=10, decimal_places=2, required=False)
    available = serializers.BooleanField(required=False)
    order = serializers.IntegerField(min_value=0, required=False)


class MenuItemExtraInputSerializer(serializers.Serializer):
    extra_id = serializers.UUIDField()
    price_override = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True
    )


class MenuItemExtraUpdateSerializer(serializers.Serializer):
    price_override = serializers.DecimalField(
        max_digits=10, decimal_places=2, required=False, allow_null=True
    )


class MenuItemAssignExtraGroupsSerializer(serializers.Serializer):
    extra_group_ids = serializers.ListField(
        child=serializers.UUIDField(), required=True
    )
