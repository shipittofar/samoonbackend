from django.urls import path

from promotions.api import views

app_name = "promotions"

urlpatterns = [
    path("", views.PromotionListView.as_view(), name="list"),
    path("active/", views.ActivePromotionsView.as_view(), name="active"),
    path("<uuid:promotion_id>/", views.PromotionDetailView.as_view(), name="detail"),
    path("<uuid:promotion_id>/activate/", views.ActivatePromotionView.as_view(), name="activate"),
]
