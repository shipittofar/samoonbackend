from django.contrib import admin

from loyalty.models import LoyaltyAccount, LoyaltyProgram, LoyaltyReward, LoyaltyTransaction, Redemption


@admin.register(LoyaltyProgram)
class LoyaltyProgramAdmin(admin.ModelAdmin):
    list_display = ("tenant", "enabled", "silver_at", "gold_at", "platinum_at", "expiry_months")


@admin.register(LoyaltyAccount)
class LoyaltyAccountAdmin(admin.ModelAdmin):
    list_display = ("tenant", "user", "points", "lifetime_points", "last_activity_at")
    raw_id_fields = ("user",)


@admin.register(LoyaltyTransaction)
class LoyaltyTransactionAdmin(admin.ModelAdmin):
    list_display = ("account", "type", "points", "description", "created_at")
    list_filter = ("type",)
    raw_id_fields = ("account", "order", "appointment", "actor")


@admin.register(LoyaltyReward)
class LoyaltyRewardAdmin(admin.ModelAdmin):
    list_display = ("tenant", "name", "points_cost", "minimum_tier", "active")


@admin.register(Redemption)
class RedemptionAdmin(admin.ModelAdmin):
    list_display = ("tenant", "code", "reward_name", "points", "status", "created_at")
    list_filter = ("status",)
    raw_id_fields = ("account", "used_by")
