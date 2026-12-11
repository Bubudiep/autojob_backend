from django.urls import path
from rest_framework.routers import DefaultRouter

from .views import VIEWSETS, CompanySettingsView, DashboardStatsView, MemberViewSet

router = DefaultRouter()
for key, viewset in VIEWSETS.items():
    router.register(key, viewset, basename=key)
router.register("members", MemberViewSet, basename="members")

urlpatterns = [
    path("settings/", CompanySettingsView.as_view(), name="company-settings"),
    path("dashboard/stats/", DashboardStatsView.as_view(), name="dashboard-stats"),
    *router.urls,
]
