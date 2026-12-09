from rest_framework import serializers

from menu.i18n import localize
from menu.models import ExtraGroup


class ExtraGroupOutputSerializer(serializers.ModelSerializer):
    class Meta:
        model = ExtraGroup
        fields = [
            "id",
            "branch_id",
            "name",
            "description",
            "selection_type",
            "required",
            "min_selection",
            "max_selection",
            "order",
            "is_active",
            "created_at",
        ]

    def to_representation(self, instance):
        return localize(super().to_representation(instance), instance)
