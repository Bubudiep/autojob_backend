from django.db import transaction
from django.db.models import Count, Q
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.companies.features import company_features
from apps.companies.models import Company
from apps.companies.serializers import MyCompanySerializer
from apps.companies.tenancy import HasCompanyAccess
from apps.companies.theme import effective_theme
from apps.console.permissions import IsPlatformAdmin

from .models import AppModule, CompanyApp
from .serializers import AppModuleSerializer, CompanyAppItemSerializer, company_row_data
from .services import company_app_rows, workspace_apps


class WorkspaceView(APIView):
    """GET /api/workspace/ — NewFrontend: giao diện + danh sách app trên sidebar của công ty hiện tại."""

    permission_classes = [HasCompanyAccess]

    def get(self, request):
        company = request.company
        return Response({
            "company": MyCompanySerializer(company, context={"request": request}).data,
            "theme": effective_theme(company),
            "features": company_features(company),
            "apps": workspace_apps(company, request.role),
        })


def app_usage() -> dict[int, int]:
    """app_id → số công ty đang dùng."""
    total = Company.objects.count()
    rows = CompanyApp.objects.values("app_id").annotate(
        on=Count("id", filter=Q(is_enabled=True)), configured=Count("id")
    )
    by_app = {r["app_id"]: r for r in rows}
    out = {}
    for app in AppModule.objects.only("id", "is_core", "is_default"):
        r = by_app.get(app.id, {"on": 0, "configured": 0})
        if app.is_core:
            out[app.id] = total
        else:
            out[app.id] = r["on"] + (total - r["configured"] if app.is_default else 0)
    return out


class AppModuleViewSet(viewsets.ModelViewSet):
    """/api/console/apps/ — danh mục app của nền tảng."""

    permission_classes = [IsPlatformAdmin]
    serializer_class = AppModuleSerializer
    queryset = AppModule.objects.all()
    pagination_class = None

    def get_serializer_context(self):
        ctx = super().get_serializer_context()
        if self.request.method == "GET":
            ctx["usage"] = app_usage()
        return ctx

    def destroy(self, request, *args, **kwargs):
        if self.get_object().is_core:
            return Response({"detail": "App lõi không xoá được, chỉ ngừng cung cấp (is_active=false)."},
                            status=status.HTTP_409_CONFLICT)
        return super().destroy(request, *args, **kwargs)


class CompanyAppsMixin:
    """Gắn vào CompanyViewSet: GET/PUT /api/console/companies/<id>/apps/."""

    @action(detail=True, methods=["get", "put"])
    def apps(self, request, pk=None):
        company = self.get_object()
        if request.method == "PUT":
            items = CompanyAppItemSerializer(data=request.data.get("apps", []), many=True)
            items.is_valid(raise_exception=True)
            with transaction.atomic():
                for it in items.validated_data:
                    app = it["app"]
                    CompanyApp.objects.update_or_create(
                        company=company, app=app,
                        defaults={
                            "is_enabled": True if app.is_core else it["enabled"],
                            "order": it.get("order"),
                            "label": it.get("label", "").strip(),
                            "group": it.get("group", "").strip(),
                        },
                    )
        rows = company_app_rows(company, include_inactive=False)
        return Response([company_row_data(r) for r in rows])

    @action(detail=True, methods=["post"], url_path="apps/reset")
    def apps_reset(self, request, pk=None):
        """Bỏ cấu hình riêng → công ty dùng app bật sẵn của danh mục."""
        company = self.get_object()
        CompanyApp.objects.filter(company=company).delete()
        return Response([company_row_data(r) for r in company_app_rows(company)])
