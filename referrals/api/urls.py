from django.urls import path

from referrals.api import views

app_name = "referrals"

urlpatterns = [
    path("preview/<str:code>/", views.PreviewView.as_view(), name="preview"),
    path("me/", views.MeView.as_view(), name="me"),
    path("me/referrals/", views.MyReferralsView.as_view(), name="my-referrals"),
    path("me/claim/", views.ClaimView.as_view(), name="claim"),
    path("admin/overview/", views.OverviewView.as_view(), name="admin-overview"),
    path("admin/programs/", views.ProgramsView.as_view(), name="admin-programs"),
    path("admin/programs/<uuid:program_id>/", views.ProgramDetailView.as_view(), name="admin-program"),
    path("admin/programs/<uuid:program_id>/history/", views.ProgramHistoryView.as_view(), name="admin-program-history"),
    path("admin/referrals/", views.ReferralsView.as_view(), name="admin-referrals"),
    path("admin/referrals/<uuid:referral_id>/", views.ReferralDetailView.as_view(), name="admin-referral"),
    path("admin/referrals/<uuid:referral_id>/approve/", views.ReferralActionView.as_view(action="approve"), name="admin-approve"),
    path("admin/referrals/<uuid:referral_id>/reject/", views.ReferralActionView.as_view(action="reject"), name="admin-reject"),
    path("admin/referrals/<uuid:referral_id>/reverse/", views.ReferralActionView.as_view(action="reverse"), name="admin-reverse"),
    path("admin/codes/", views.CodesView.as_view(), name="admin-codes"),
    path("admin/codes/<uuid:user_id>/", views.CodeDetailView.as_view(), name="admin-code"),
]
