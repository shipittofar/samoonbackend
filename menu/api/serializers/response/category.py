from rest_framework import serializers

from menu.i18n import localize
from menu.models import MenuCategory


class MenuCategoryOutputSerializer(serializers.ModelSerializer):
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
            "is_active",
            "created_at",
            "updated_at",
        ]

    def to_representation(self, instance):
        return localize(super().to_representation(instance), instance)


class ConsoleCategoryOutputSerializer(MenuCategoryOutputSerializer):
    """For the people who edit the menu: also the text in other languages."""

    class Meta(MenuCategoryOutputSerializer.Meta):
        fields = [*MenuCategoryOutputSerializer.Meta.fields, "translations"]
