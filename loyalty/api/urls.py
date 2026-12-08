from django.urls import path

from loyalty.api import views

app_name = "loyalty"

t = "tenants/<uuid:tenant_id>/"
c = "console/tenants/<uuid:tenant_id>/"

urlpatterns = [
    path("mine/", views.MyClubsView.as_view(), name="mine"),
    path(t, views.SummaryView.as_view(), name="summary"),
    path(f"{t}transactions/", views.TransactionsView.as_view(), name="transactions"),
    path(f"{t}rewards/<uuid:reward_id>/redeem/", views.RedeemView.as_view(), name="redeem"),
    path("redemptions/<uuid:redemption_id>/give-back/", views.GiveBackView.as_view(), name="give-back"),
    path(f"{c}program/", views.ProgramView.as_view(), name="program"),
    path(f"{c}stats/", views.StatsView.as_view(), name="stats"),
    path(f"{c}rewards/", views.RewardsView.as_view(), name="rewards"),
    path(f"{c}rewards/<uuid:reward_id>/", views.RewardDetailView.as_view(), name="reward"),
    path(f"{c}codes/lookup/", views.CodeLookupView.as_view(), name="code-lookup"),
    path(f"{c}codes/<uuid:redemption_id>/use/", views.UseCodeView.as_view(), name="code-use"),
    path(f"{c}members/", views.MembersView.as_view(), name="members"),
    path(f"{c}members/<uuid:account_id>/adjust/", views.AdjustView.as_view(), name="adjust"),
]
