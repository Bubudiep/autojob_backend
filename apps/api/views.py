from django.contrib.auth import get_user_model
from django.db.models import BooleanField, Count, Q
from rest_framework import serializers, status, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.pagination import PageNumberPagination
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.approvals.models import ApprovalRequest
from apps.accounts.models import User as Account
from apps.companies.models import CompanySettings
from apps.companies.tenancy import HasCompanyAccess
from apps.payroll.models import Advance, SalaryHold
from apps.workforce.models import EmploymentHistory, Worker

from apps.console.serializers import AccountSerializer
from apps.modules.access import RESOURCE_APPS, AppEnabled

from .permissions import ResourcePermission, is_company_admin
from .resources import RESOURCES, Resource
from .serializers import TenantScopedSerializer, build_serializer

User = get_user_model()
TRUE_VALUES = {"1", "true", "True", "yes"}


class Pagination(PageNumberPagination):
    page_size = 50
    page_size_query_param = "page_size"
    max_page_size = 500


class ResourceViewSet(viewsets.ModelViewSet):
    resource: Resource
    permission_classes = [IsAuthenticated, HasCompanyAccess, AppEnabled, ResourcePermission]
    filter_backends = [SearchFilter, OrderingFilter]
    pagination_class = Pagination

    def get_queryset(self):
        res, request = self.resource, self.request
        model = res.model
        fk = [f.name for f in model._meta.fields if f.many_to_one and f.name != "company"]
        m2m = [f.name for f in model._meta.many_to_many]
        qs = model.objects.filter(company=request.company).select_related(*fk).prefetch_related(*m2m)

        if request.role == Account.Role.WORKER and not res.public:
            qs = qs.filter(**{res.worker_path: request.user})

        for name in res.filters:
            value = request.query_params.get(name)
            if value in (None, ""):
                continue
            field = model._meta.get_field(name)
            if isinstance(field, BooleanField):
                value = value in TRUE_VALUES
            qs = qs.filter(**{name: value})
        return qs

    def _forced_fields(self) -> dict:
        """Giá trị server tự gán: công ty, người tạo, hồ sơ NLĐ của chính worker."""
        res, request = self.resource, self.request
        forced = {}
        field_names = {f.name for f in res.model._meta.fields}
        if "user" in res.read_only_fields:
            forced["user"] = request.user
        if request.role == Account.Role.WORKER and res.worker_path:
            if res.worker_path == "user":
                forced["user"] = request.user
            elif res.worker_path == "worker__user":
                worker = Worker.objects.filter(company=request.company, user=request.user).first()
                if worker is None:
                    raise PermissionDenied("Tài khoản chưa có hồ sơ lao động trong công ty này.")
                forced["worker"] = worker
        if self.action == "create":
            for audit_field in res.creator_fields:
                if audit_field in field_names and audit_field not in forced:
                    forced[audit_field] = request.user
        return forced

    def perform_create(self, serializer):
        forced = self._forced_fields()
        # Không ghi đè người tạo nếu client gửi hợp lệ (admin tạo hộ)
        for key in self.resource.creator_fields:
            if serializer.validated_data.get(key) is not None:
                forced.pop(key, None)
        missing = [
            f.name
            for f in self.resource.model._meta.fields
            if f.many_to_one and not f.null and f.name != "company"
            and serializer.validated_data.get(f.name) is None and forced.get(f.name) is None
        ]
        if missing:
            raise ValidationError({name: "Trường này là bắt buộc." for name in missing})
        serializer.save(company=self.request.company, **forced)

    def perform_update(self, serializer):
        forced = self._forced_fields()
        for key in self.resource.creator_fields:
            forced.pop(key, None)
        serializer.save(**forced)


def build_viewset(resource: Resource) -> type[ResourceViewSet]:
    return type(
        f"{resource.model.__name__}ViewSet",
        (ResourceViewSet,),
        {
            "resource": resource,
            "serializer_class": build_serializer(resource),
            "search_fields": list(resource.search),
            "ordering_fields": list(resource.ordering) + ["created_at", "updated_at", "id"],
        },
    )


VIEWSETS = {r.key: build_viewset(r) for r in RESOURCES}


# --- Thành viên công ty ------------------------------------------------------
class MemberSerializer(AccountSerializer):
    """Tài khoản trong công ty hiện tại (admin công ty quản lý nhân viên của mình)."""

    class Meta(AccountSerializer.Meta):
        read_only_fields = (*AccountSerializer.Meta.read_only_fields, "company")

    def validate(self, attrs):
        # company luôn là công ty hiện tại (header X-Company-Key), không lấy từ client
        attrs["company"] = self.context["request"].company
        return super().validate(attrs)


class MemberViewSet(viewsets.ModelViewSet):
    """Tài khoản của công ty hiện tại. Staff xem được; chỉ admin/owner tạo / sửa / khoá."""

    serializer_class = MemberSerializer
    permission_classes = [IsAuthenticated, HasCompanyAccess, AppEnabled]
    required_apps = RESOURCE_APPS["members"]
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["username", "full_name", "phone", "email"]
    ordering_fields = ["date_joined", "role", "full_name", "username", "last_login"]
    pagination_class = Pagination

    def get_queryset(self):
        if self.request.role == Account.Role.WORKER:
            raise PermissionDenied()
        qs = Account.objects.filter(company=self.request.company).select_related("company", "profile")
        role = self.request.query_params.get("role")
        return qs.filter(role=role) if role else qs

    def _check_admin(self, target=None, new_role=None):
        if not is_company_admin(self.request):
            raise PermissionDenied("Chỉ quản trị công ty mới quản lý được tài khoản.")
        is_owner = self.request.role == Account.Role.OWNER
        if not is_owner and (
            (target is not None and target.role == Account.Role.OWNER) or new_role == Account.Role.OWNER
        ):
            raise PermissionDenied("Chỉ chủ công ty mới thao tác được với tài khoản chủ.")

    def perform_create(self, serializer):
        self._check_admin(new_role=serializer.validated_data.get("role"))
        serializer.save()

    def perform_update(self, serializer):
        self._check_admin(serializer.instance, serializer.validated_data.get("role"))
        serializer.save()

    def perform_destroy(self, instance):
        self._check_admin(instance)
        if instance.pk == self.request.user.pk:
            raise PermissionDenied("Không tự xoá tài khoản của mình.")
        instance.is_active = False  # khoá thay vì xoá để giữ lịch sử
        instance.save(update_fields=["is_active"])


# --- Cài đặt công ty (singleton) --------------------------------------------
class CompanySettingsSerializer(TenantScopedSerializer):
    company_code = serializers.CharField(source="company.code", read_only=True)

    class Meta:
        model = CompanySettings
        exclude = ("company", "legacy_id")
        read_only_fields = ("created_at", "updated_at")


class CompanySettingsView(APIView):
    permission_classes = [IsAuthenticated, HasCompanyAccess, AppEnabled]
    required_apps = RESOURCE_APPS["settings"]

    def _get(self, request):
        obj, _ = CompanySettings.objects.get_or_create(
            company=request.company, defaults={"display_name": request.company.name}
        )
        return obj

    def get(self, request):
        return Response(CompanySettingsSerializer(self._get(request), context={"request": request}).data)

    def patch(self, request):
        if not is_company_admin(request):
            raise PermissionDenied("Chỉ quản trị mới sửa được cài đặt.")
        ser = CompanySettingsSerializer(self._get(request), data=request.data, partial=True, context={"request": request})
        ser.is_valid(raise_exception=True)
        ser.save()
        return Response(ser.data)


# --- Dashboard --------------------------------------------------------------
class DashboardStatsView(APIView):
    permission_classes = [IsAuthenticated, HasCompanyAccess]

    def get(self, request):
        c = request.company
        if request.role == Account.Role.WORKER:
            worker = Worker.objects.filter(company=c, user=request.user).first()
            current = (
                EmploymentHistory.objects.filter(company=c, worker=worker, status="working")
                .select_related("factory")
                .first()
                if worker
                else None
            )
            return Response(
                {
                    "role": "worker",
                    "worker_id": worker.id if worker else None,
                    "current_factory": current.factory.name if current else None,
                    "advances_pending": Advance.objects.filter(company=c, worker=worker, status="pending").count()
                    if worker
                    else 0,
                }
            )

        workers = Worker.objects.filter(company=c).aggregate(
            total=Count("id"), pending=Count("id", filter=Q(approval_status="pending"))
        )
        working_by_factory = list(
            EmploymentHistory.objects.filter(company=c, status="working")
            .values("factory__name")
            .annotate(total=Count("id"))
            .order_by("-total")
        )
        return Response(
            {
                "role": request.role,
                "workers_total": workers["total"],
                "workers_pending": workers["pending"],
                "working_total": sum(r["total"] for r in working_by_factory),
                "working_by_factory": working_by_factory,
                "advances_pending": Advance.objects.filter(company=c, status__in=["pending", "recruiter_approved"]).count(),
                "salary_holds_open": SalaryHold.objects.filter(company=c, status__in=["received", "approved"]).count(),
                "approvals_pending": ApprovalRequest.objects.filter(company=c, status="pending").count(),
            },
            status=status.HTTP_200_OK,
        )
