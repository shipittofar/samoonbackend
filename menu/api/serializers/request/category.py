from rest_framework import serializers

from menu.i18n import clean_translations


class _SwitchField(serializers.BooleanField):
    # A plain BooleanField reads "not sent" in a multipart form as False,
    # which would hide the category on every other edit.
    default_empty_html = serializers.empty


class _TranslationsField(serializers.Serializer):
    # {"en": {"name": "...", "description": "..."}}: replaces all of them; not
    # sent = unchanged. JSONField: multipart forms send it as a JSON string.
    translations = serializers.JSONField(required=False)

    def validate_translations(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("Must be an object of languages.")
        return clean_translations(value)


# insert one obj
class MenuCategoryInputSerializer(_TranslationsField):
    branch_id = serializers.UUIDField()
    name = serializers.CharField(max_length=255)
    description = serializers.CharField(
        max_length=1000, required=False, allow_blank=True, default=""
    )
    image = serializers.ImageField(required=False, allow_null=True)
    image_asset_id = serializers.UUIDField(required=False, allow_null=True)
    sort_order = serializers.IntegerField(default=0, min_value=0)
    is_active = _SwitchField(default=True)


class MenuCategoryUpdateSerializer(_TranslationsField):
    name = serializers.CharField(max_length=255, required=False)
    description = serializers.CharField(
        max_length=1000, required=False, allow_blank=True
    )
    image = serializers.ImageField(required=False, allow_null=True)
    image_asset_id = serializers.UUIDField(required=False, allow_null=True)
    sort_order = serializers.IntegerField(min_value=0, required=False)
    is_active = _SwitchField(required=False)


# insert bulk obj
class MenuCategoryBulkCreateInputSerializer(serializers.Serializer):
    categories = MenuCategoryInputSerializer(many=True, allow_empty=False, max_length=500)