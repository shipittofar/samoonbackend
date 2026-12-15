from rest_framework import serializers

from accounts.models import User


class ConsoleCustomerResponseSerializer(serializers.ModelSerializer):
    """Console customer identity plus scoped activity counts.

    Branch membership is omitted: the list is already tenant- or branch-scoped,
    and embedding branches would require extra queries without a current UI
    contract for that payload.
    """

    orders_count = serializers.IntegerField(read_only=True)
    reservations_count = serializers.IntegerField(read_only=True)
    last_activity_at = serializers.DateTimeField(read_only=True, allow_null=True)
    phone_number = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = [
            "id",
            "first_name",
            "last_name",
            "email",
            "phone_number",
            "orders_count",
            "reservations_count",
            "last_activity_at",
        ]

    def get_phone_number(self, obj):
        return obj.phone_number or None


class ConsoleCustomerBranchSerializer(serializers.Serializer):
    branch_id = serializers.UUIDField()
    branch_name = serializers.CharField()
    orders_count = serializers.IntegerField()
    reservations_count = serializers.IntegerField()
    last_activity_at = serializers.DateTimeField()


class ConsoleCustomerDetailResponseSerializer(ConsoleCustomerResponseSerializer):
    """One customer's profile at one business: every number is this tenant's
    only. Money is in the branches' menu currency and leaves out cancelled orders."""

    currency = serializers.CharField(read_only=True)
    total_spent = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)
    avg_order_value = serializers.DecimalField(max_digits=14, decimal_places=2, read_only=True)
    favorite_item = serializers.CharField(read_only=True, allow_null=True)
    last_order_at = serializers.DateTimeField(read_only=True, allow_null=True)
    first_activity_at = serializers.DateTimeField(read_only=True)
    branches = ConsoleCustomerBranchSerializer(many=True, read_only=True)

    class Meta(ConsoleCustomerResponseSerializer.Meta):
        fields = ConsoleCustomerResponseSerializer.Meta.fields + [
            "is_verified",
            "currency",
            "total_spent",
            "avg_order_value",
            "favorite_item",
            "last_order_at",
            "first_activity_at",
            "branches",
        ]
