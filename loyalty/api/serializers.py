from rest_framework import serializers

from loyalty.models import TIERS, LoyaltyAccount, LoyaltyProgram, LoyaltyReward, LoyaltyTransaction, Redemption


class ProgramSerializer(serializers.ModelSerializer):
    silver_at = serializers.IntegerField(min_value=1, max_value=100_000_000)
    gold_at = serializers.IntegerField(min_value=2, max_value=100_000_000)
    platinum_at = serializers.IntegerField(min_value=3, max_value=100_000_000)
    expiry_months = serializers.IntegerField(min_value=0, max_value=60)
    spend_per_point = serializers.DictField(child=serializers.CharField(max_length=24), required=False)
    rates = serializers.SerializerMethodField()

    class Meta:
        model = LoyaltyProgram
        fields = ["enabled", "spend_per_point", "rates", "silver_at", "gold_at", "platinum_at", "expiry_months"]

    def get_rates(self, obj):
        return obj.rates()


class RewardSerializer(serializers.ModelSerializer):
    minimum_tier = serializers.ChoiceField(choices=[("", "")] + [(t, t) for t in TIERS], required=False, allow_blank=True)
    points_cost = serializers.IntegerField(min_value=1, max_value=10_000_000)

    class Meta:
        model = LoyaltyReward
        fields = ["id", "name", "description", "points_cost", "minimum_tier", "active", "expires_at", "sort_order", "created_at"]
        read_only_fields = ["id", "created_at"]


class AccountSerializer(serializers.ModelSerializer):
    class Meta:
        model = LoyaltyAccount
        fields = ["id", "points", "lifetime_points", "last_activity_at", "created_at"]


class TransactionSerializer(serializers.ModelSerializer):
    order_number = serializers.CharField(source="order.order_number", default=None, read_only=True)

    class Meta:
        model = LoyaltyTransaction
        fields = ["id", "type", "points", "description", "order_number", "created_at"]


class RedemptionSerializer(serializers.ModelSerializer):
    customer_name = serializers.SerializerMethodField()
    customer_phone = serializers.CharField(source="account.user.phone_number", default="", read_only=True)
    used_branch_name = serializers.CharField(source="used_branch.name", default="", read_only=True)

    class Meta:
        model = Redemption
        fields = [
            "id", "code", "reward_name", "points", "status", "created_at", "used_at", "used_branch_name",
            "customer_name", "customer_phone",
        ]

    def get_customer_name(self, obj):
        u = obj.account.user
        return " ".join(filter(None, [u.first_name, u.last_name])) or ""


class MemberSerializer(serializers.ModelSerializer):
    name = serializers.SerializerMethodField()
    phone = serializers.CharField(source="user.phone_number", default="", read_only=True)
    tier = serializers.SerializerMethodField()

    class Meta:
        model = LoyaltyAccount
        fields = ["id", "name", "phone", "points", "lifetime_points", "tier", "last_activity_at"]

    def get_name(self, obj):
        return " ".join(filter(None, [obj.user.first_name, obj.user.last_name])) or ""

    def get_tier(self, obj):
        return self.context["program"].tier_for(obj.lifetime_points)


class CodeLookupSerializer(serializers.Serializer):
    code = serializers.CharField(max_length=12)


class UseCodeSerializer(serializers.Serializer):
    branch_id = serializers.UUIDField(required=False, allow_null=True)


class AdjustSerializer(serializers.Serializer):
    points = serializers.IntegerField(min_value=-1_000_000, max_value=1_000_000)
    reason = serializers.CharField(max_length=200)

    def validate_points(self, value):
        if value == 0:
            raise serializers.ValidationError("Not zero.")
        return value
