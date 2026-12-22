from django.contrib import admin

from referrals.models import Referral, ReferralCode, ReferralEvent, ReferralProgram


@admin.register(ReferralProgram)
class ReferralProgramAdmin(admin.ModelAdmin):
    list_display = ("name", "is_default", "is_personal", "active", "currency", "referrer_reward", "referee_reward")
    list_filter = ("active", "is_default", "is_personal")


@admin.register(ReferralCode)
class ReferralCodeAdmin(admin.ModelAdmin):
    list_display = ("code", "user", "active", "program", "created_at")
    search_fields = ("code", "user__phone_number", "user__email")
    raw_id_fields = ("user",)


class EventInline(admin.TabularInline):
    model = ReferralEvent
    extra = 0
    readonly_fields = ("action", "note", "actor", "created_at")


@admin.register(Referral)
class ReferralAdmin(admin.ModelAdmin):
    list_display = ("code", "referrer", "referee", "status", "created_at")
    list_filter = ("status", "source")
    search_fields = ("code", "referrer__phone_number", "referee__phone_number")
    raw_id_fields = ("referrer", "referee", "order", "appointment", "referrer_tx", "referee_tx")
    readonly_fields = ("rules", "flags")
    inlines = [EventInline]
