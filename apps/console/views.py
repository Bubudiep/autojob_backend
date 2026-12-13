"""API quản trị nền tảng: /api/console/...  (app admin/ gọi các API này)."""

import secrets
import shutil
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.db.models import Count, OuterRef, ProtectedError, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import CompanyAccessGrant, User
from apps.api.views import Pagination
from apps.companies.models import Company, CompanyFile, Plan
from apps.companies.storage import company_root, disk_usage, generate_company_key
from apps.modules.views import CompanyAppsMixin
from apps.workforce.models import Factory, RecruitmentEntity, Worker

from .permissions import IsPlatformAdmin
from .serializers import AccountSerializer, CompanySerializer, PlanSerializer


class PlanViewSet(viewsets.ModelViewSet):
    permission_classes = [IsPlatformAdmin]
    serializer_class = PlanSerializer
    queryset = Plan.objects.annotate(companies_count=Count("companies")).order_by("order", "price_per_month")

    def destroy(self, request, *args, **kwargs):
        plan = self.get_object()
        if plan.companies.exists():
            return Response({"detail": "Gói đang được công ty sử dụng, hãy ngừng bán (is_active=false)."},
                            status=status.HTTP_409_CONFLICT)
        return super().destroy(request, *args, **kwargs)


class CompanyViewSet(CompanyAppsMixin, viewsets.ModelViewSet):
    permission_classes = [IsPlatformAdmin]
    serializer_class = CompanySerializer
    parser_classes = [JSONParser, MultiPartParser, FormParser]
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["code", "name", "tax_code", "phone", "email"]
    ordering_fields = ["name", "code", "created_at", "plan_expires_at"]
    pagination_class = Pagination

    def get_queryset(self):
        def count(model):
            sub = model.objects.filter(company=OuterRef("pk")).order_by().values("company").annotate(n=Count("id")).values("n")
            return Coalesce(Subquery(sub), 0)

        qs = (
            Company.objects.select_related("plan")
            .annotate(users_count=Count("users"), workers_count=count(Worker),
                      factories_count=count(Factory), partners_count=count(RecruitmentEntity))
            .order_by("name")
        )
        active = self.request.query_params.get("is_active")
        if active in ("true", "false"):
            qs = qs.filter(is_active=active == "true")
        plan = self.request.query_params.get("plan")
        return qs.filter(plan_id=plan) if plan else qs

    def destroy(self, request, *args, **kwargs):
        """Chỉ xoá được công ty chưa có dữ liệu nghiệp vụ. Thư mục file chuyển vào files/_deleted/."""
        company = self.get_object()
        code = company.code
        try:
            with transaction.atomic():
                User.objects.filter(company=company).delete()
                CompanyFile.objects.filter(company=company).delete()
                company.delete()
        except ProtectedError:
            return Response(
                {"detail": "Công ty còn dữ liệu nghiệp vụ (lao động, lịch sử, lương...). Hãy khoá công ty thay vì xoá."},
                status=status.HTTP_409_CONFLICT,
            )
        src = company_root(code)
        if src.exists():
            trash = Path(settings.MEDIA_ROOT) / "_deleted"
            trash.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(trash / f"{code}-{timezone.now():%Y%m%d%H%M%S}"))
        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(detail=True, methods=["post"], url_path="regenerate-key")
    def regenerate_key(self, request, pk=None):
        company = self.get_object()
        company.api_key = generate_company_key()
        company.save(update_fields=["api_key", "updated_at"])
        return Response({"api_key": company.api_key})

    @action(detail=True, methods=["post"])
    def enter(self, request, pk=None):
        """Vào app công ty ở chế độ quản trị (quyền owner): trả URL mở app frontend kèm mã dùng một lần."""
        company = self.get_object()
        if not company.is_active:
            return Response({"detail": "Công ty đang bị khoá."}, status=status.HTTP_400_BAD_REQUEST)
        grant = CompanyAccessGrant.objects.create(
            admin=request.user,
            company=company,
            code=secrets.token_urlsafe(32),
            code_expires=timezone.now() + timedelta(minutes=2),
            ip_address=request.META.get("REMOTE_ADDR"),
        )
        base = settings.NEW_FRONTEND_URL if request.data.get("target") == "new" else settings.FRONTEND_URL
        return Response({"url": f"{base}/quan-tri-nen-tang#code={grant.code}"})

    @action(detail=True, methods=["get"])
    def usage(self, request, pk=None):
        company = self.get_object()
        users = User.objects.filter(company=company).aggregate(
            total=Count("id"),
            active=Count("id", filter=Q(is_active=True)),
            **{r: Count("id", filter=Q(role=r)) for r in User.Role.values},
        )
        by_category = list(
            CompanyFile.objects.filter(company=company).values("category").annotate(files=Count("id"))
        )
        return Response(
            {
                "users": users,
                "max_users": company.max_users,
                "workers": Worker.objects.filter(company=company).count(),
                "max_workers": company.max_workers,
                "factories": Factory.objects.filter(company=company).count(),
                "max_factories": company.max_factories,
                "partners": RecruitmentEntity.objects.filter(company=company).count(),
                "max_partners": company.max_partners,
                "storage_used_bytes": company.storage_used_bytes(),
                "storage_on_disk_bytes": disk_usage(company.code),
                "max_storage_bytes": company.max_storage_bytes,
                "files_by_category": by_category,
            }
        )


class AccountViewSet(viewsets.ModelViewSet):
    """Tài khoản nhân viên các công ty. Lọc: ?company=<id>&role=&is_active=&search="""

    permission_classes = [IsPlatformAdmin]
    serializer_class = AccountSerializer
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["username", "full_name", "phone", "email", "login_id"]
    ordering_fields = ["username", "full_name", "date_joined", "last_login", "role"]
    pagination_class = Pagination

    def get_queryset(self):
        qs = User.objects.filter(company__isnull=False).select_related("company", "profile")
        params = self.request.query_params
        if params.get("company"):
            qs = qs.filter(company_id=params["company"])
        if params.get("role"):
            qs = qs.filter(role=params["role"])
        if params.get("is_active") in ("true", "false"):
            qs = qs.filter(is_active=params["is_active"] == "true")
        return qs


class ConsoleStatsView(APIView):
    permission_classes = [IsPlatformAdmin]

    def get(self, request):
        companies = Company.objects.aggregate(
            total=Count("id"), active=Count("id", filter=Q(is_active=True)),
            expiring=Count("id", filter=Q(plan_expires_at__lte=timezone.localdate() + timezone.timedelta(days=30))),
        )
        return Response(
            {
                "companies": companies,
                "users_total": User.objects.filter(company__isnull=False).count(),
                "plans": list(Plan.objects.annotate(n=Count("companies")).values("id", "name", "n")),
            }
        )
