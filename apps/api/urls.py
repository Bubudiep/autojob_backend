from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.payroll.views import (
    PayrollImportView,
    PayrollTemplateView,
    RankingImportView,
    RankingTemplateView,
    RankingView,
)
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
    path("rankings/", RankingView.as_view(), name="rankings"),
    path("rankings/import/", RankingImportView.as_view(), name="rankings-import"),
    path("rankings/template/", RankingTemplateView.as_view(), name="rankings-template"),
    path("imports/<str:kind>/", PayrollImportView.as_view(), name="payroll-import"),
    path("imports/<str:kind>/template/", PayrollTemplateView.as_view(), name="payroll-import-template"),
    *router.urls,
]
