from rest_framework import serializers

from menu.i18n import localize
from menu.models import MenuCategory
from menu.api.serializers.response.item import MenuItemOutputSerializer

__all__ = [
    "MenuCategoryWithItemsOutputSerializer",
    "MenuItemOutputSerializer",
]


class MenuCategoryWithItemsOutputSerializer(serializers.ModelSerializer):
    items = MenuItemOutputSerializer(many=True, read_only=True)

    class Meta:
        model = MenuCategory
        fields = [
            "id",
            "branch_id",
            "name",
            "slug",
            "description",
            "image",
            "sort_order",
            "items",
            "created_at",
            "updated_at",
        ]

    def to_representation(self, instance):
        return localize(super().to_representation(instance), instance)
