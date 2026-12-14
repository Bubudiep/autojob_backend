from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.payroll.views import (
    HourStatsView,
    LastWorkingDayView,
    PayrollImportView,
    PayrollTemplateView,
    RankingImportView,
    RankingTemplateView,
    RankingView,
    SalaryEstimateView,
)
from apps.trash.views import DeletedRecordViewSet

from .views import (
    VIEWSETS,
    CompanyPlanView,
    CompanySettingsView,
    DashboardStatsView,
    EmploymentExportView,
    MemberViewSet,
    PrefixPreviewView,
    QuickWorkerCreateView,
    RecruiterReportView,
    WorkerCccdImageView,
    WorkerEraseView,
    WorkforceChecksView,
)

router = DefaultRouter()
for key, viewset in VIEWSETS.items():
    router.register(key, viewset, basename=key)
router.register("members", MemberViewSet, basename="members")
router.register("trash", DeletedRecordViewSet, basename="trash")

urlpatterns = [
    path("settings/", CompanySettingsView.as_view(), name="company-settings"),
    path("settings/prefix-preview/", PrefixPreviewView.as_view(), name="settings-prefix-preview"),
    path("settings/plan/", CompanyPlanView.as_view(), name="company-plan"),
    path("dashboard/stats/", DashboardStatsView.as_view(), name="dashboard-stats"),
    path("dashboard/workforce/", WorkforceChecksView.as_view(), name="dashboard-workforce"),
    path("dashboard/my-report/", RecruiterReportView.as_view(), name="dashboard-my-report"),
    path("hour-stats/", HourStatsView.as_view(), name="hour-stats"),
    path("salary-estimate/", SalaryEstimateView.as_view(), name="salary-estimate"),
    path("tools/last-working-day/", LastWorkingDayView.as_view(), name="last-working-day"),
    path("rankings/", RankingView.as_view(), name="rankings"),
    path("rankings/import/", RankingImportView.as_view(), name="rankings-import"),
    path("rankings/template/", RankingTemplateView.as_view(), name="rankings-template"),
    path("exports/employment/", EmploymentExportView.as_view(), name="employment-export"),
    path("imports/<str:kind>/", PayrollImportView.as_view(), name="payroll-import"),
    path("imports/<str:kind>/template/", PayrollTemplateView.as_view(), name="payroll-import-template"),
    path("workers/quick-create/", QuickWorkerCreateView.as_view(), name="worker-quick-create"),
    path("workers/<int:pk>/cccd-image/", WorkerCccdImageView.as_view(), name="worker-cccd-image"),
    path("workers/<int:pk>/erase-personal-data/", WorkerEraseView.as_view(), name="worker-erase"),
    *router.urls,
]
