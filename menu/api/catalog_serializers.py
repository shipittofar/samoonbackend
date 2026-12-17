"""Platform catalog — what superusers send and see."""
from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from rest_framework import serializers

from menu.models import CatalogCategory, CatalogExtraGroup, CatalogItem, CatalogTag, MenuPicture
from menu.models.catalog import TRANSLATION_LANGUAGES
from menu.models.extra_group import ExtraGroupSelectionType
from tenants.constants.business_type import BusinessType

HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")
MAX_EXTRAS = 50
BASE_FIELDS = [
    "id", "name", "description", "translations", "business_types", "is_active", "sort_order",
    "created_at", "updated_at",
]


def _clean_translations(value, *, description: bool = True) -> dict:
    if value in (None, ""):
        return {}
    if not isinstance(value, dict):
        raise serializers.ValidationError("translations must be an object like {\"en\": {\"name\": ...}}.")
    clean = {}
    for language, entry in value.items():
        if language not in TRANSLATION_LANGUAGES:
            raise serializers.ValidationError(f"Unsupported language '{language}'. Use: {', '.join(TRANSLATION_LANGUAGES)}.")
        if not isinstance(entry, dict):
            raise serializers.ValidationError(f"translations.{language} must be an object.")
        name = str(entry.get("name") or "").strip()
        if len(name) > 255:
            raise serializers.ValidationError(f"translations.{language}.name is too long.")
        row = {"name": name} if name else {}
        if description:
            text = str(entry.get("description") or "").strip()
            if len(text) > 2000:
                raise serializers.ValidationError(f"translations.{language}.description is too long.")
            if text:
                row["description"] = text
        if row:
            clean[language] = row
    return clean


class CatalogEntrySerializer(serializers.ModelSerializer):
    business_types = serializers.ListField(
        child=serializers.ChoiceField(choices=BusinessType.choices), required=False, allow_empty=True
    )

    def validate_name(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("Name is required.")
        return value

    def validate_translations(self, value):
        return _clean_translations(value)

    def validate_business_types(self, value):
        return list(dict.fromkeys(value or []))


class CatalogImageMixin(serializers.Serializer):
    """Picture by upload id (purpose catalog_image); null removes it."""

    image_asset_id = serializers.UUIDField(write_only=True, required=False, allow_null=True)
    image_url = serializers.SerializerMethodField()

    def get_image_url(self, obj) -> str | None:
        asset = getattr(obj, "image_asset", None)
        return asset.public_url() if asset else None

    def _save_image(self, instance, provided: bool, asset_id) -> None:
        if not provided:
            return
        from uploads.services.attach import _mark, detach_asset, get_ready_asset
        from uploads.state import UploadAssetStatus

        previous = instance.image_asset
        if asset_id is None:
            if previous:
                detach_asset(previous)
            instance.image_asset = None
        else:
            ready = get_ready_asset(
                asset_id=asset_id, user=self.context["request"].user, purpose="catalog_image", instance=instance
            )
            if previous and previous.id != ready.id:
                detach_asset(previous)
            instance.image_asset = ready
            _mark(ready, UploadAssetStatus.ATTACHED, attached_to_type=instance._meta.label, attached_to_id=str(instance.pk))
        instance.save(update_fields=["image_asset", "updated_at"])

    def create(self, validated_data):
        provided = "image_asset_id" in validated_data
        asset_id = validated_data.pop("image_asset_id", None)
        instance = super().create(validated_data)
        self._save_image(instance, provided, asset_id)
        return instance

    def update(self, instance, validated_data):
        provided = "image_asset_id" in validated_data
        asset_id = validated_data.pop("image_asset_id", None)
        instance = super().update(instance, validated_data)
        self._save_image(instance, provided, asset_id)
        return instance


IMAGE_FIELDS = ["image_asset_id", "image_url"]


class CatalogCategorySerializer(CatalogImageMixin, CatalogEntrySerializer):
    item_count = serializers.SerializerMethodField()

    class Meta:
        model = CatalogCategory
        fields = BASE_FIELDS + IMAGE_FIELDS + ["item_count"]
        read_only_fields = ["id", "created_at", "updated_at"]

    def get_item_count(self, obj) -> int:
        return obj.items.count()


class CatalogTagSerializer(CatalogImageMixin, CatalogEntrySerializer):
    class Meta:
        model = CatalogTag
        fields = BASE_FIELDS + IMAGE_FIELDS + ["icon", "color"]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_color(self, value):
        if value and not HEX_COLOR.match(value):
            raise serializers.ValidationError("Color must look like #2ecc71.")
        return value

    def validate_icon(self, value):
        if len(value or "") > 16:
            raise serializers.ValidationError("Icon must be at most 16 characters.")
        return value


class CatalogExtraGroupSerializer(CatalogEntrySerializer):
    class Meta:
        model = CatalogExtraGroup
        fields = BASE_FIELDS + ["selection_type", "required", "min_selection", "max_selection", "extras"]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate_extras(self, value):
        if not isinstance(value, list):
            raise serializers.ValidationError("extras must be a list.")
        if len(value) > MAX_EXTRAS:
            raise serializers.ValidationError(f"At most {MAX_EXTRAS} options.")
        clean, seen = [], set()
        for index, extra in enumerate(value, start=1):
            if not isinstance(extra, dict):
                raise serializers.ValidationError(f"Option {index} must be an object.")
            name = str(extra.get("name") or "").strip()
            if not name or len(name) > 255:
                raise serializers.ValidationError(f"Option {index} needs a name (up to 255 characters).")
            if name.lower() in seen:
                raise serializers.ValidationError(f"Option '{name}' appears twice.")
            seen.add(name.lower())
            try:
                price = Decimal(str(extra.get("price") if extra.get("price") not in (None, "") else "0"))
            except InvalidOperation:
                raise serializers.ValidationError(f"Option '{name}': price must be a number.")
            if price < 0 or price >= Decimal("100000000"):
                raise serializers.ValidationError(f"Option '{name}': price is out of range.")
            clean.append({
                "name": name,
                "price": str(price.quantize(Decimal("0.01"))),
                "translations": _clean_translations(extra.get("translations"), description=False),
            })
        return clean

    def validate(self, attrs):
        current = self.instance
        get = lambda key: attrs.get(key, getattr(current, key, None) if current else None)  # noqa: E731
        selection = get("selection_type") or ExtraGroupSelectionType.SINGLE
        min_sel = get("min_selection") or 0
        max_sel = get("max_selection") or 1
        if selection == ExtraGroupSelectionType.SINGLE:
            max_sel = 1
            attrs["max_selection"] = 1
        if min_sel > max_sel:
            raise serializers.ValidationError({"min_selection": "Cannot be more than the maximum."})
        if get("required") and min_sel < 1:
            attrs["min_selection"] = 1
        return attrs


class CatalogItemSerializer(CatalogImageMixin, CatalogEntrySerializer):
    category = serializers.PrimaryKeyRelatedField(queryset=CatalogCategory.objects.all())
    category_name = serializers.CharField(source="category.name", read_only=True)
    tags = serializers.PrimaryKeyRelatedField(queryset=CatalogTag.objects.all(), many=True, required=False)
    extra_groups = serializers.PrimaryKeyRelatedField(
        queryset=CatalogExtraGroup.objects.all(), many=True, required=False
    )
    suggested_price = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=Decimal("0"), required=False
    )

    class Meta:
        model = CatalogItem
        fields = BASE_FIELDS + IMAGE_FIELDS + [
            "category", "category_name", "suggested_price", "calories", "preparation_time",
            "tags", "extra_groups",
        ]
        read_only_fields = ["id", "created_at", "updated_at"]


MAX_WORDS = 50


class _WordsField(serializers.ListField):
    """Short names, trimmed and without repeats."""

    child = serializers.CharField(max_length=100, allow_blank=True)

    def to_internal_value(self, data):
        rows = [" ".join(word.split()) for word in super().to_internal_value(data)]
        rows = list(dict.fromkeys(word for word in rows if word))
        if len(rows) > MAX_WORDS:
            raise serializers.ValidationError(f"At most {MAX_WORDS}.")
        return rows


class MenuPictureSerializer(CatalogImageMixin, CatalogEntrySerializer):
    keywords = _WordsField(required=False)
    category_words = _WordsField(required=False)

    class Meta:
        model = MenuPicture
        fields = BASE_FIELDS + IMAGE_FIELDS + ["keywords", "category_words"]
        read_only_fields = ["id", "created_at", "updated_at"]

    def validate(self, attrs):
        # A picture entry without its picture is nothing to suggest.
        if attrs.get("image_asset_id") is None and (self.instance is None or "image_asset_id" in attrs):
            raise serializers.ValidationError({"image_asset_id": "Choose a picture."})
        return attrs


SERIALIZERS = {
    "categories": CatalogCategorySerializer,
    "items": CatalogItemSerializer,
    "tags": CatalogTagSerializer,
    "extra-groups": CatalogExtraGroupSerializer,
}


class CatalogImportSerializer(serializers.Serializer):
    kind = serializers.ChoiceField(choices=list(SERIALIZERS))
    ids = serializers.ListField(child=serializers.UUIDField(), allow_empty=False)
    branch_ids = serializers.ListField(child=serializers.UUIDField(), required=False, allow_empty=True)
    prices = serializers.DictField(child=serializers.CharField(), required=False)
    language = serializers.CharField(required=False, allow_blank=True)
