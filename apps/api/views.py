from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import BooleanField, Count, Q
from django.utils import timezone
from rest_framework import serializers, status, viewsets
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.pagination import PageNumberPagination
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User as Account
from apps.approvals.models import ApprovalRequest
from apps.audit.personal_data import ERASED_NAME, delete_company_file, erase_worker, log_access
from apps.audit.recorder import record
from apps.companies.features import feature_labels
from apps.companies.models import CompanySettings
from apps.companies.serializers import CompanyFileSerializer
from apps.companies.tenancy import HasCompanyAccess
from apps.companies.uid import allocate as allocate_uid
from apps.companies.uid import company_prefix, normalize_prefix, plan_worker_prefix
from apps.companies.views import CompanyFileViewSet
from apps.console.serializers import AccountSerializer
from apps.core.throttles import heavy_throttles
from apps.core.uploads import prepare_upload
from apps.modules.access import RESOURCE_APPS, AppEnabled
from apps.payroll.models import Advance, SalaryHold
from apps.trash.services import move_to_trash
from apps.workforce import checks as workforce_checks
from apps.workforce import recruiter_report
from apps.workforce.models import CccdVersion, EmploymentHistory, Worker
from apps.workforce.scope import request_staff_scope

from .permissions import ResourcePermission, is_company_admin
from .resources import RESOURCES, Resource
from .rules import enforce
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
        elif request.role == Account.Role.STAFF:
            qs = self._staff_filter(qs)

        # Lao động đã tuyển (bản gốc staff/recruited): NLĐ có lần đi làm do mình tuyển
        if model is Worker and request.query_params.get("recruited_by_me") in TRUE_VALUES:
            qs = qs.filter(employment_histories__recruiter_staff=request.user).distinct()

        for name in res.filters:
            value = request.query_params.get(name)
            if value in (None, ""):
                continue
            field = model._meta.get_field(name)
            if isinstance(field, BooleanField):
                value = value in TRUE_VALUES
            qs = qs.filter(**{name: value})
        return qs

    def retrieve(self, request, *args, **kwargs):
        response = super().retrieve(request, *args, **kwargs)
        # AJ-604: ghi lại ai mở hồ sơ / CCCD của NLĐ
        if self.resource.key == "workers":
            log_access(request, self.get_object(), "worker")
        elif self.resource.key == "cccd-versions":
            version = self.get_object()
            log_access(request, version.worker, "cccd_version", version.pk)
        return response

    def list(self, request, *args, **kwargs):
        response = super().list(request, *args, **kwargs)
        worker_id = request.query_params.get("worker")
        if self.resource.key == "cccd-versions" and worker_id and str(worker_id).isdigit():
            worker = Worker.objects.filter(company=request.company, pk=worker_id).first()
            if worker is not None and response.data.get("count"):
                log_access(request, worker, "cccd_version")
        return response

    def _staff_filter(self, qs):
        """AJ-205: staff chỉ thấy bản ghi của mình (staff_own) / trong phạm vi (staff_worker ∈ staff_set)."""
        res, request = self.resource, self.request
        if res.staff_own:
            own = Q()
            for name in res.staff_own:
                own |= Q(**{name: request.user})
            return qs.filter(own)
        if res.staff_worker:
            allowed = getattr(request_staff_scope(request), res.staff_set)
            return qs.filter(**{f"{res.staff_worker}__in": allowed})
        return qs

    def _check_staff_write(self, serializer):
        """AJ-205: luật ghi của staff, theo bản gốc (staff-permissions.ts + rule PocketBase)."""
        res, request = self.resource, self.request
        if request.role != Account.Role.STAFF:
            return
        data, instance = serializer.validated_data, serializer.instance
        model = res.model

        if model is Worker and instance is None:
            # Cài đặt công ty: chỉ người quản lý nhà máy (đang được phân công) mới thêm NLĐ
            settings = CompanySettings.objects.filter(company=request.company).first()
            if settings and settings.worker_create_managers_only and not request_staff_scope(request).factories:
                raise PermissionDenied("Công ty chỉ cho người quản lý nhà máy thêm người lao động.")
            return

        if model is EmploymentHistory:
            # canReportJoin / canUseEmploymentFactory: nhà máy mình quản lý, hoặc công ty cho chọn mọi nhà máy
            factory = data.get("factory")
            if factory is None or (instance is not None and factory.id == instance.factory_id):
                return
            if factory.id in request_staff_scope(request).factories:
                return
            settings = CompanySettings.objects.filter(company=request.company).first()
            if settings and settings.staff_employment_factory_scope == "all":
                return
            raise PermissionDenied("Bạn chỉ báo đi làm được ở nhà máy mình đang quản lý.")

        if model is SalaryHold:
            if instance is None:
                # rule tạo: staff = mình, trạng thái "Đã nhận", lịch sử đi làm do mình tuyển
                history = data.get("employment_history")
                if history is None or history.recruiter_staff_id != request.user.pk:
                    raise PermissionDenied("Chỉ tạo giữ lương cho người lao động do bạn tuyển.")
                if data.get("status", SalaryHold.Status.RECEIVED) != SalaryHold.Status.RECEIVED:
                    raise PermissionDenied("Phiếu giữ lương mới phải ở trạng thái Đã nhận.")
                return
            # rule sửa: staff chỉ huỷ phiếu của mình khi còn "Đã nhận"
            if instance.status != SalaryHold.Status.RECEIVED or data.get("status") != SalaryHold.Status.CANCELLED:
                raise PermissionDenied("Bạn chỉ huỷ được phiếu giữ lương đang ở trạng thái Đã nhận.")
            return

        if res.staff_worker and res.staff_worker != "id":
            worker = data.get(res.staff_worker)
            if worker is not None and worker.id not in getattr(request_staff_scope(request), res.staff_set):
                raise PermissionDenied("Người lao động này không thuộc phạm vi của bạn (nhà máy bạn quản lý / người bạn tuyển).")

    def perform_destroy(self, instance):
        # advances-withdraw-rule: staff chỉ rút đơn mình gửi / mình chuyển lên khi admin chưa xử lý
        if (
            self.request.role == Account.Role.STAFF
            and isinstance(instance, Advance)
            and instance.status != Advance.Status.RECRUITER_APPROVED
        ):
            raise PermissionDenied("Chỉ rút được đơn ứng lương ở trạng thái Người tuyển đã duyệt (admin chưa xử lý).")
        before, pk = self.get_serializer(instance).data, instance.pk
        with transaction.atomic():
            move_to_trash(self.request, self.resource.key, instance)  # vào mục Đã xoá cho admin kiểm tra / khôi phục
            if self.resource.audit:
                record(self.request, self.resource.key, "delete", instance, before=before, record_id=pk)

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
        if self.action != "create" and res.model is SalaryHold and request.role == Account.Role.STAFF:
            forced["cancelled_at"] = timezone.now()
        if self.action == "create":
            for audit_field in res.creator_fields:
                if audit_field in field_names and audit_field not in forced:
                    forced[audit_field] = request.user
        return forced

    def perform_create(self, serializer):
        forced = self._forced_fields()
        # Không ghi đè người tạo nếu client gửi hợp lệ (admin tạo hộ); staff không tạo hộ được field "của mình"
        staff = self.request.role == Account.Role.STAFF
        for key in self.resource.creator_fields:
            if serializer.validated_data.get(key) is not None and not (staff and key in self.resource.staff_own):
                forced.pop(key, None)
        self._check_staff_write(serializer)
        enforce(self.request, self.resource.model, serializer)
        missing = [
            f.name
            for f in self.resource.model._meta.fields
            if f.many_to_one and not f.null and f.name != "company"
            and serializer.validated_data.get(f.name) is None and forced.get(f.name) is None
        ]
        if missing:
            raise ValidationError({name: "Trường này là bắt buộc." for name in missing})
        # AJ-106: tự cấp UID khi tạo hồ sơ / lịch sử đi làm mà không nhập tay
        data = serializer.validated_data
        if self.resource.model is Worker and not (data.get("uid") or "").strip():
            forced["uid"] = allocate_uid(self.request.company, "user")
        elif self.resource.model is EmploymentHistory and not (data.get("uid") or "").strip():
            forced["uid"] = allocate_uid(self.request.company, "employment_history", data.get("join_date"))
        with transaction.atomic():
            serializer.save(company=self.request.company, **forced)
            if self.resource.audit:
                record(self.request, self.resource.key, "create", serializer.instance, after=serializer.data)

    def perform_update(self, serializer):
        self._check_staff_write(serializer)
        enforce(self.request, self.resource.model, serializer)
        forced = self._forced_fields()
        for key in self.resource.creator_fields:
            forced.pop(key, None)
        before = self.get_serializer(serializer.instance).data
        with transaction.atomic():
            serializer.save(**forced)
            if self.resource.audit:
                record(self.request, self.resource.key, "update", serializer.instance, before=before, after=serializer.data)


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
        with transaction.atomic():
            serializer.save()
            record(self.request, "members", "create", serializer.instance, after=serializer.data)

    def perform_update(self, serializer):
        self._check_admin(serializer.instance, serializer.validated_data.get("role"))
        before = self.get_serializer(serializer.instance).data
        with transaction.atomic():
            serializer.save()
            record(self.request, "members", "update", serializer.instance, before=before, after=serializer.data)

    def perform_destroy(self, instance):
        self._check_admin(instance)
        if instance.pk == self.request.user.pk:
            raise PermissionDenied("Không tự xoá tài khoản của mình.")
        with transaction.atomic():
            instance.is_active = False  # khoá thay vì xoá để giữ lịch sử
            instance.save(update_fields=["is_active"])
            record(self.request, "members", "update", instance, before={"is_active": True}, after={"is_active": False})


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
        with transaction.atomic():
            if request.data.get("apply_prefix_to_workers") is True and "account_code_prefix" in ser.validated_data:
                self._apply_prefix(request, ser.validated_data["account_code_prefix"])
            ser.save()
        return Response(ser.data)

    @staticmethod
    def _apply_prefix(request, value: str) -> None:
        """Đổi tiền tố UID của NLĐ hiện có. Chạy trước khi lưu cài đặt để còn biết tiền tố cũ."""
        from apps.audit.models import StaffActionLog

        from .signals import emit

        company = request.company
        CompanySettings.objects.select_for_update().get(company=company)
        try:
            plan = plan_worker_prefix(company, value)
        except ValueError as e:
            raise ValidationError({"account_code_prefix": str(e)}) from e
        if not plan:
            return
        new, renumbered = normalize_prefix(company, value), []
        now = timezone.now()
        for w, uid in plan:
            if w.uid.strip()[-6:] != uid[-6:]:
                renumbered.append([w.uid, uid])
            w.uid, w.updated_at = uid, now
        Worker.objects.bulk_update([w for w, _ in plan], ["uid", "updated_at"], batch_size=1000)
        StaffActionLog.objects.create(
            company=company, actor=request.user, actor_role_snapshot=request.role, target_collection="workers",
            action=StaffActionLog.Action.UPDATE, before={"prefix": company_prefix(company)},
            after={"prefix": new, "workers": len(plan), "renumbered": renumbered},
            note=f"Đổi tiền tố UID sang {new} cho {len(plan)} người lao động",
        )
        emit(plan[0][0], "updated")  # 1 sự kiện là đủ để các máy khác tải lại danh sách


class PrefixPreviewView(APIView):
    """GET /api/settings/prefix-preview/?prefix= — bao nhiêu NLĐ sẽ đổi UID nếu áp dụng tiền tố mới."""

    permission_classes = [IsAuthenticated, HasCompanyAccess, AppEnabled]
    required_apps = RESOURCE_APPS["settings"]

    def get(self, request):
        if not is_company_admin(request):
            raise PermissionDenied("Chỉ quản trị mới sửa được cài đặt.")
        prefix = request.query_params.get("prefix", "")
        try:
            plan = plan_worker_prefix(request.company, prefix)
        except ValueError as e:
            raise ValidationError({"account_code_prefix": str(e)}) from e
        return Response({
            "prefix": normalize_prefix(request.company, prefix),
            "count": len(plan),
            "renumbered": sum(w.uid.strip()[-6:] != uid[-6:] for w, uid in plan),
            "samples": [{"from": w.uid, "to": uid} for w, uid in plan[:3]],
        })


def _plan_dict(plan) -> dict:
    return {"id": plan.pk, "code": plan.code, "name": plan.name, "description": plan.description,
            "price_per_month": int(plan.price_per_month), "features": feature_labels(plan.features),
            "max_users": plan.max_users, "max_workers": plan.max_workers, "max_factories": plan.max_factories,
            "max_partners": plan.max_partners,
            "max_storage_bytes": plan.max_storage_mb * 1024 * 1024 if plan.max_storage_mb is not None else None}


class CompanyPlanView(APIView):
    """GET /api/settings/plan/ — gói đang dùng, hạn dùng, mức đã dùng / hạn mức (đã tính ghi đè riêng của công ty)
    và các gói đang bán để so sánh. Chỉ chủ / quản trị công ty; đổi gói do quản trị nền tảng làm."""

    permission_classes = [IsAuthenticated, HasCompanyAccess]

    def get(self, request):
        from apps.companies.models import Plan
        from apps.workforce.models import Factory, RecruitmentEntity

        if not is_company_admin(request):
            raise PermissionDenied("Chỉ chủ / quản trị công ty xem được thông tin gói.")
        c = request.company
        today = timezone.localdate()
        usage = [
            {"key": "users", "label": "Tài khoản", "used": User.objects.filter(company=c, is_active=True).count(),
             "limit": c.max_users},
            {"key": "workers", "label": "Người lao động", "used": Worker.objects.filter(company=c).count(),
             "limit": c.max_workers},
            {"key": "factories", "label": "Nhà máy", "used": Factory.objects.filter(company=c).count(),
             "limit": c.max_factories},
            {"key": "partners", "label": "Nhà chính / đối tác",
             "used": RecruitmentEntity.objects.filter(company=c).count(), "limit": c.max_partners},
            {"key": "storage", "label": "Dung lượng", "used": c.storage_used_bytes(), "limit": c.max_storage_bytes,
             "unit": "bytes"},
        ]
        return Response({
            "plan": _plan_dict(c.plan) if c.plan else None,
            "plan_started_at": c.plan_started_at,
            "plan_expires_at": c.plan_expires_at,
            "plan_expired": c.plan_expired,
            "days_left": (c.plan_expires_at - today).days if c.plan_expires_at else None,
            "usage": usage,
            "plans": [_plan_dict(p) for p in Plan.objects.filter(is_active=True)],
        })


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
                    # hồ sơ lao động (công ty nhập) đã có STK → trang chủ không nhắc NLĐ cài ngân hàng
                    "worker_bank_set": bool(worker and worker.bank_account_number.strip() and worker.bank_name.strip()),
                    "advances_pending": Advance.objects.filter(company=c, worker=worker, status="pending").count()
                    if worker
                    else 0,
                }
            )

        workers = Worker.objects.filter(company=c)
        histories = EmploymentHistory.objects.filter(company=c, status="working")
        advances = Advance.objects.filter(company=c, status__in=["pending", "recruiter_approved"])
        holds = SalaryHold.objects.filter(company=c, status__in=["received", "approved"])
        approvals = ApprovalRequest.objects.filter(company=c, status="pending")
        extra = {}
        if request.role == Account.Role.STAFF:
            # AJ-205: số liệu trong phạm vi của staff (nhà máy quản lý + người mình tuyển)
            scope = request_staff_scope(request)
            workers = workers.filter(id__in=scope.workers)
            histories = histories.filter(id__in=scope.histories)
            advances = advances.filter(Q(recruiter=request.user) | Q(requested_by=request.user))
            holds = holds.filter(staff=request.user)
            approvals = approvals.filter(creator=request.user)
            extra["managed_factories"] = len(scope.factories)
        counts = workers.aggregate(total=Count("id"), pending=Count("id", filter=Q(approval_status="pending")))
        working_by_factory = list(histories.values("factory__name").annotate(total=Count("id")).order_by("-total"))
        return Response(
            {
                "role": request.role,
                "workers_total": counts["total"],
                "workers_pending": counts["pending"],
                "working_total": sum(r["total"] for r in working_by_factory),
                "working_by_factory": working_by_factory,
                "advances_pending": advances.count(),
                "salary_holds_open": holds.count(),
                "approvals_pending": approvals.count(),
                **extra,
            },
            status=status.HTTP_200_OK,
        )

class WorkerEraseView(APIView):
    """POST /api/workers/<id>/erase-personal-data/ — AJ-604: quản trị xoá dữ liệu cá nhân của NLĐ theo yêu cầu.

    Body: confirm = họ tên hiện tại của NLĐ (gõ lại để tránh bấm nhầm), reason. Không khôi phục được.
    """

    permission_classes = [IsAuthenticated, HasCompanyAccess, AppEnabled]
    required_apps = RESOURCE_APPS["workers"]

    def post(self, request, pk):
        if not is_company_admin(request):
            raise PermissionDenied("Chỉ quản trị mới xoá được dữ liệu cá nhân.")
        worker = Worker.objects.filter(company=request.company, pk=pk).select_related("user").first()
        if worker is None:
            return Response({"detail": "Không tìm thấy người lao động."}, status=404)
        if worker.full_name == ERASED_NAME:
            raise ValidationError({"detail": "Dữ liệu cá nhân của người này đã được xoá."})
        if (request.data.get("confirm") or "").strip() != worker.full_name.strip():
            raise ValidationError({"confirm": "Gõ đúng họ tên người lao động để xác nhận."})
        if not (request.data.get("reason") or "").strip():
            raise ValidationError({"reason": "Ghi lý do (vd: NLĐ yêu cầu xoá dữ liệu ngày …)."})
        return Response(erase_worker(request, worker))

def run_create(viewset_cls, request, data):
    """Tạo bản ghi qua đúng viewset (quyền, phạm vi staff, luật ghi, UID, nhật ký) như gọi POST riêng lẻ."""
    view = viewset_cls(request=request, format_kwarg=None, action="create", kwargs={})
    view.check_permissions(request)
    serializer = view.get_serializer(data=data)
    serializer.is_valid(raise_exception=True)
    view.perform_create(serializer)
    return serializer


def run_update(viewset_cls, request, instance, data):
    """Sửa một phần bản ghi qua đúng viewset (quyền, luật ghi, nhật ký) như gọi PATCH riêng lẻ."""
    view = viewset_cls(request=request, format_kwarg=None, action="partial_update", kwargs={"pk": instance.pk})
    view.check_permissions(request)
    view.check_object_permissions(request, instance)
    serializer = view.get_serializer(instance, data=data, partial=True)
    serializer.is_valid(raise_exception=True)
    view.perform_update(serializer)
    return serializer


def save_cccd_upload(request, upload):
    """Lưu ảnh CCCD thành CompanyFile (tính dung lượng gói). Ảnh CCCD đi theo app Lao động, không cần app Tài liệu."""
    if not (getattr(upload, "content_type", "") or "").startswith("image/"):
        raise ValidationError({"file": "Chỉ nhận file ảnh."})
    upload = prepare_upload(upload, strict_image=True)  # ảnh hỏng → báo lỗi; nén về IMAGE_MAX_SIDE
    view = CompanyFileViewSet(request=request, format_kwarg=None, action="create", kwargs={})
    fs = CompanyFileSerializer(data={"file": upload, "category": "documents"}, context=view.get_serializer_context())
    fs.is_valid(raise_exception=True)
    view.perform_create(fs)
    return fs.instance


def _digits(value) -> str:
    return "".join(ch for ch in value or "" if ch.isdigit())


class WorkerCccdImageView(APIView):
    """POST / DELETE /api/workers/<pk>/cccd-image/ — AJ-203, như CccdManager bản gốc.

    Ảnh gắn vào phiên bản CCCD ứng với số CCCD hiện tại của hồ sơ; chưa có thì tạo phiên bản mới, đánh dấu
    đang dùng và tắt cờ ở phiên bản cũ (ensureCccdVersion). POST multipart: side=front|back, file=ảnh — thay
    ảnh cũ (file cũ bị xoá hẳn). DELETE ?side=front|back — gỡ ảnh. Staff chỉ trong phạm vi NLĐ của mình.
    """

    permission_classes = [IsAuthenticated, HasCompanyAccess, AppEnabled]
    required_apps = RESOURCE_APPS["workers"]
    parser_classes = [MultiPartParser, FormParser]
    SIDES = {"front": "front_image", "back": "back_image"}

    def _target(self, request, pk, side):
        if request.role not in ("owner", "admin", "staff"):
            raise PermissionDenied("Chỉ nhân viên / quản trị quản lý ảnh CCCD.")
        field = self.SIDES.get(side or "")
        if field is None:
            raise ValidationError({"side": "Chọn mặt trước (front) hoặc mặt sau (back)."})
        workers = VIEWSETS["workers"](request=request, format_kwarg=None, action="retrieve", kwargs={})
        worker = workers.get_queryset().filter(pk=pk).first()
        if worker is None:
            return None, field, None
        number = _digits(worker.cccd)
        if len(number) not in (9, 12):
            raise ValidationError({"cccd": "Nhập số CCCD (9 hoặc 12 chữ số) cho hồ sơ trước khi thêm ảnh."})
        return worker, field, number

    def _version(self, request, worker, number, create):
        versions = CccdVersion.objects.filter(company=request.company, worker=worker)
        version = next((v for v in versions if _digits(v.cccd_number) == number), None)
        if not create:
            return version
        if version is None:
            version = run_create(VIEWSETS["cccd-versions"], request, {
                "worker": worker.pk, "cccd_number": number, "is_current": True}).instance
        elif not version.is_current:
            version = run_update(VIEWSETS["cccd-versions"], request, version, {"is_current": True}).instance
        versions.exclude(pk=version.pk).filter(is_current=True).update(is_current=False)
        return version

    def post(self, request, pk):
        worker, field, number = self._target(request, pk, request.data.get("side"))
        if worker is None:
            return Response({"detail": "Không tìm thấy người lao động."}, status=404)
        upload = request.FILES.get("file")
        if upload is None:
            raise ValidationError({"file": "Chọn ảnh."})
        saved = None
        try:
            with transaction.atomic():
                version = self._version(request, worker, number, create=True)
                old = getattr(version, field)
                saved = save_cccd_upload(request, upload)
                version = run_update(VIEWSETS["cccd-versions"], request, version, {field: saved.pk}).instance
                transaction.on_commit(lambda: delete_company_file(old))
        except Exception:
            if saved is not None:
                saved.file.delete(save=False)
            raise
        return Response(VIEWSETS["cccd-versions"].serializer_class(version, context={"request": request}).data)

    def delete(self, request, pk):
        worker, field, number = self._target(request, pk, request.query_params.get("side"))
        if worker is None:
            return Response({"detail": "Không tìm thấy người lao động."}, status=404)
        with transaction.atomic():
            version = self._version(request, worker, number, create=False)
            if version is None or getattr(version, field) is None:
                return Response(status=204)
            old = getattr(version, field)
            run_update(VIEWSETS["cccd-versions"], request, version, {field: None})
            transaction.on_commit(lambda: delete_company_file(old))
        return Response(status=204)


class QuickWorkerCreateView(APIView):
    """POST /api/workers/quick-create/ (multipart) — AJ-208, như QuickWorkerAccountDialog bản gốc.

    Một lần tạo: hồ sơ NLĐ (+ UID) → ảnh CCCD mặt trước / sau + phiên bản CCCD → lịch sử đi làm (+ UID, snapshot).
    Mọi bước đi qua viewset tương ứng nên giữ nguyên quyền / phạm vi staff / luật ghi; lỗi ở bước nào thì
    huỷ toàn bộ (kể cả file ảnh đã lưu).
    Field: full_name, phone, cccd, cccd_issue_date, date_of_birth, gender, address, bank_*, factory, join_date,
    main_house, recruiter_staff, employee_code, note, front_image, back_image.
    """

    permission_classes = [IsAuthenticated, HasCompanyAccess, AppEnabled]
    required_apps = RESOURCE_APPS["workers"]
    parser_classes = [MultiPartParser, FormParser, JSONParser]
    REQUIRED = {"full_name": "Nhập tên thật", "phone": "Nhập số điện thoại", "cccd": "Nhập số CCCD",
                "date_of_birth": "Nhập ngày sinh", "cccd_issue_date": "Nhập ngày cấp CCCD",
                "address": "Nhập địa chỉ thường trú", "factory": "Chọn nhà máy", "join_date": "Nhập ngày vào làm"}
    WORKER_FIELDS = ("full_name", "phone", "cccd", "cccd_issue_date", "date_of_birth", "gender", "address",
                     "bank_name", "bank_account_number", "bank_account_name", "bank_account_note")

    def post(self, request):
        if request.role not in ("owner", "admin", "staff"):
            raise PermissionDenied("Chỉ nhân viên / quản trị tạo nhanh hồ sơ.")
        data = request.data
        val = {k: (data.get(k) or "").strip() if isinstance(data.get(k), str) else data.get(k) for k in data}
        errors = {k: msg for k, msg in self.REQUIRED.items() if not val.get(k)}
        if errors:
            raise ValidationError(errors)
        cccd = "".join(ch for ch in val["cccd"] if ch.isdigit())
        dup = Worker.objects.filter(company=request.company, cccd=cccd).first() if cccd else None
        if dup is not None:
            raise ValidationError({"cccd": f"CCCD này đã có hồ sơ: {dup.full_name or dup.uid} (UID {dup.uid or '—'})."})

        saved_files = []
        try:
            with transaction.atomic():
                worker = run_create(VIEWSETS["workers"], request, {
                    **{k: val.get(k) or "" for k in self.WORKER_FIELDS},
                    "date_of_birth": val["date_of_birth"], "cccd_issue_date": val["cccd_issue_date"],
                    "approval_status": "approved", "status": "active",
                }).instance
                version = None
                images = {}
                for side in ("front_image", "back_image"):
                    upload = request.FILES.get(side)
                    if upload is not None:
                        f = save_cccd_upload(request, upload)
                        saved_files.append(f)
                        images[side] = f.pk
                if images:
                    version = run_create(VIEWSETS["cccd-versions"], request, {
                        "worker": worker.pk, "cccd_number": worker.cccd, "is_current": True, **images,
                    }).instance
                history = run_create(VIEWSETS["employment-histories"], request, {
                    "worker": worker.pk, "factory": val["factory"], "join_date": val["join_date"],
                    "status": "working", "main_house": val.get("main_house") or None,
                    "recruiter_staff": val.get("recruiter_staff") or (request.user.pk if request.role == "staff" else None),
                    "employee_code": "".join(ch for ch in (val.get("employee_code") or "") if ch.isalnum()),
                    "cccd_version": version.pk if version else None,
                    "worker_name_snapshot": worker.full_name, "worker_cccd_snapshot": worker.cccd,
                    "worker_address_snapshot": worker.address, "worker_date_of_birth_snapshot": worker.date_of_birth,
                    "cccd_issue_date": worker.cccd_issue_date, "note": val.get("note") or "",
                }).instance
        except Exception:
            for f in saved_files:
                f.file.delete(save=False)
            raise
        return Response({"worker": worker.pk, "uid": worker.uid, "employment_history": history.pk,
                         "history_uid": history.uid, "cccd_version": version.pk if version else None}, status=201)

class WorkforceChecksView(APIView):
    """GET /api/dashboard/workforce/?month=current|previous — AJ-501: CCCD làm nhiều nhà máy, ảnh CCCD 7 ngày,
    mã NV trùng 90 ngày (bản gốc OtherDashboard). Staff: trong phạm vi lịch sử đi làm xem được."""

    permission_classes = [IsAuthenticated, HasCompanyAccess, AppEnabled]
    required_apps = RESOURCE_APPS["employment-histories"]

    def get(self, request):
        if request.role == Account.Role.WORKER:
            raise PermissionDenied("Chỉ nhân viên / quản trị xem được.")
        histories = EmploymentHistory.objects.filter(company=request.company)
        if request.role == Account.Role.STAFF:
            histories = histories.filter(id__in=request_staff_scope(request).histories)
        offset = -1 if request.query_params.get("month") == "previous" else 0
        return Response(workforce_checks.build(histories, timezone.localdate(), offset))


class RecruiterReportView(APIView):
    """GET /api/dashboard/my-report/ — báo cáo tháng này của người đang đăng nhập với vai trò người tuyển.

    Chưa từng tuyển ai → is_recruiter = false. Công ty tắt "Nhân viên xem người mình tuyển" → staff chỉ nhận
    con số, không có danh sách tên."""

    permission_classes = [IsAuthenticated, HasCompanyAccess, AppEnabled]
    required_apps = RESOURCE_APPS["employment-histories"]

    def get(self, request):
        if request.role == Account.Role.WORKER:
            raise PermissionDenied("Chỉ nhân viên / quản trị xem được.")
        today = timezone.localdate()
        if not recruiter_report.is_recruiter(request.company, request.user):
            return Response({"is_recruiter": False})
        rows = recruiter_report.build(request.company, request.user, today)
        show_names = True
        if request.role == Account.Role.STAFF:
            settings = CompanySettings.objects.filter(company=request.company).first()
            show_names = settings is None or settings.staff_see_recruited
        return Response({
            "is_recruiter": True,
            "month": today.strftime("%Y-%m"),
            "counts": {kind: len(items) for kind, items in rows.items()},
            "rows": rows if show_names else None,
        })


class EmploymentExportView(APIView):
    """POST /api/exports/employment/ — AJ-503: xuất Excel lịch sử đi làm (bản gốc /api/staff/export).

    Body JSON: factories [id], status all|working|left, history_from YYYY-MM-DD, mode basic|full.
    Trả file .xlsx; bản sao lưu vào Tài liệu (thư mục exports) nếu còn dung lượng.
    """

    permission_classes = [IsAuthenticated, HasCompanyAccess, AppEnabled]
    required_apps = RESOURCE_APPS["employment-histories"]
    throttle_classes = heavy_throttles()

    def post(self, request):
        from datetime import date as date_cls

        from django.core.files.base import ContentFile
        from django.http import HttpResponse

        from apps.audit.models import StaffActionLog
        from apps.companies.models import CompanyFile
        from apps.workforce import export as wexport

        if request.role not in ("owner", "admin", "staff"):
            raise PermissionDenied("Chỉ nhân viên / quản trị xuất được dữ liệu.")
        data = request.data
        factories = sorted({int(x) for x in data.get("factories") or [] if str(x).isdigit()})
        if not factories:
            raise ValidationError({"factories": "Chọn ít nhất một nhà máy."})
        if len(factories) > 200:
            raise ValidationError({"factories": "Chọn tối đa 200 nhà máy."})
        try:
            history_from = date_cls.fromisoformat(str(data.get("history_from") or ""))
        except ValueError as exc:
            raise ValidationError({"history_from": "Chọn ngày bắt đầu lịch sử hợp lệ."}) from exc
        mode = data.get("mode") if data.get("mode") in wexport.MODES else "full"
        status_ = data.get("status") if data.get("status") in wexport.STATUSES else "all"
        rows = wexport.export(request.company, request.user, request.role, factories, status_, history_from, mode,
                              timezone.localdate())
        if not rows:
            return Response({"detail": "Không có dữ liệu phù hợp để xuất."}, status=404)
        content = wexport.workbook_bytes(rows, mode)
        name = f"{request.company.code.upper()}_Lich_su_NLD_{timezone.localtime():%Y%m%d_%H%M%S}.xlsx"
        saved = None
        limit = request.company.max_storage_bytes
        if limit is None or request.company.storage_used_bytes() + len(content) <= limit:
            saved = CompanyFile.objects.create(
                company=request.company, category="exports", file=ContentFile(content, name=name), original_name=name,
                size=len(content), uploaded_by=request.user,
                content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        StaffActionLog.objects.create(
            company=request.company, actor=request.user, actor_role_snapshot=request.role,
            target_collection="employment-histories", target_record=str(saved.pk if saved else ""),
            action=StaffActionLog.Action.EXPORT, note=f"Xuất Excel lịch sử đi làm ({len(rows)} dòng)",
            after={"factories": factories, "status": status_, "history_from": str(history_from), "mode": mode},
        )
        res = HttpResponse(content, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        res["Content-Disposition"] = f'attachment; filename="{name}"'
        res["X-Export-Row-Count"] = str(len(rows))
        res["Access-Control-Expose-Headers"] = "Content-Disposition, X-Export-Row-Count"
        return res
