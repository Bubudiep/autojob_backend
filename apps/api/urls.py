from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.trash.views import DeletedRecordViewSet

from .views import VIEWSETS, CompanySettingsView, DashboardStatsView, MemberViewSet

router = DefaultRouter()
for key, viewset in VIEWSETS.items():
    router.register(key, viewset, basename=key)
router.register("members", MemberViewSet, basename="members")
router.register("trash", DeletedRecordViewSet, basename="trash")

urlpatterns = [
    path("settings/", CompanySettingsView.as_view(), name="company-settings"),
    path("dashboard/stats/", DashboardStatsView.as_view(), name="dashboard-stats"),
    *router.urls,
]
