from django.urls import path
from rest_framework.routers import DefaultRouter

from apps.modules.views import AppModuleViewSet

from .views import AccountViewSet, CompanyViewSet, ConsoleStatsView, PlanViewSet

router = DefaultRouter()
router.register("companies", CompanyViewSet, basename="console-company")
router.register("plans", PlanViewSet, basename="console-plan")
router.register("accounts", AccountViewSet, basename="console-account")
router.register("apps", AppModuleViewSet, basename="console-app")

urlpatterns = [
    path("stats/", ConsoleStatsView.as_view(), name="console-stats"),
    *router.urls,
]
