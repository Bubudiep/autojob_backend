"""Nhập Excel check công / check lương (chỉ owner / admin công ty).

POST /api/imports/<attendance|salary>/            multipart: file, month (YYYY-MM), note
GET  /api/imports/<attendance|salary>/template/?month=YYYY-MM   → file Excel mẫu
"""

from django.http import Http404, HttpResponse
from django.utils import timezone
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import StaffActionLog
from apps.companies.tenancy import HasCompanyAccess, is_company_admin
from apps.modules.access import AppEnabled

from . import excel_import, monthly_hours

KINDS = {
    "attendance": (excel_import.import_attendance, "attendance-batches", "check công", "mau_check_cong"),
    "salary": (excel_import.import_salary, "salary-batches", "check lương", "mau_check_luong"),
}


class IsCompanyAdmin(HasCompanyAccess):
    message = "Chỉ quản trị công ty mới nhập được file công / lương."

    def has_permission(self, request, view):
        return super().has_permission(request, view) and is_company_admin(request)


class _Base(APIView):
    permission_classes = [IsAuthenticated, IsCompanyAdmin, AppEnabled]
    required_apps = ("payroll",)

    def kind(self, kind):
        if kind not in KINDS:
            raise Http404
        return KINDS[kind]


class PayrollImportView(_Base):
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request, kind):
        run, collection, label, _ = self.kind(kind)
        upload = request.FILES.get("file")
        if upload is None:
            return Response({"file": "Chưa chọn file."}, status=400)
        result = run(request, upload, request.data.get("month", ""), (request.data.get("note") or "").strip())
        batch = result.batch
        if batch is not None:
            StaffActionLog.objects.create(
                company=request.company, actor=request.user, actor_role_snapshot=request.role,
                target_collection=collection, target_record=str(batch.pk), action=StaffActionLog.Action.CREATE,
                note=f"Nhập {label} từ Excel: {upload.name}",
                after={"month": batch.month, "round_no": batch.round_no, "workers": result.matched_workers,
                       "rows": result.total_rows, "unmatched": len(result.unmatched)},
            )
        return Response(
            {
                "batch": batch.pk if batch else None,
                "month": batch.month if batch else None,
                "round_no": batch.round_no if batch else None,
                "total_rows": result.total_rows,
                "matched_workers": result.matched_workers,
                "unmatched": result.unmatched,
                **({} if batch else {"detail": "Không khớp được người lao động nào trong file (theo UID hoặc mã nhân viên + nhà máy)."}),
            },
            status=201 if batch else 400,
        )


class PayrollTemplateView(_Base):
    def get(self, request, kind):
        _, _, _, filename = self.kind(kind)
        month = request.query_params.get("month") or timezone.localdate().strftime("%Y-%m")
        if not excel_import.MONTH_RE.match(month):
            return Response({"month": "Tháng phải có dạng YYYY-MM."}, status=400)
        data = excel_import.template_workbook(kind, request.company, month)
        res = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        res["Content-Disposition"] = f'attachment; filename="{filename}_{month}.xlsx"'
        return res


class _RankingBase(APIView):
    """Giờ công tháng + xếp hạng — chỉ quản trị công ty (như bản gốc requireCompanyAdmin)."""

    permission_classes = [IsAuthenticated, IsCompanyAdmin, AppEnabled]
    required_apps = ("rankings",)


class RankingView(_RankingBase):
    """GET /api/rankings/?view=hours&month_from=&month_to=&factory=&employee_code=&worker_name=&status=&metric=
    GET /api/rankings/?view=seniority&factory=&join_from=&join_to="""

    def get(self, request):
        from apps.workforce.models import Factory

        params, today = request.query_params, timezone.localdate()
        if params.get("view") == "seniority":
            rows = monthly_hours.seniority_ranking(request.company, params, today)
        else:
            rows = monthly_hours.hours_ranking(request.company, params, today)
        factories = list(Factory.objects.filter(company=request.company).order_by("name").values("id", "name"))
        return Response({"rows": rows, "factories": factories})


class RankingImportView(_RankingBase):
    """POST /api/rankings/import/ (multipart: file, action=preview|commit)."""

    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        upload = request.FILES.get("file")
        action = request.data.get("action")
        if upload is None or action not in ("preview", "commit"):
            return Response({"detail": "Cần file và action = preview | commit."}, status=400)
        result = monthly_hours.import_hours(request.company, upload, commit=action == "commit")
        if result["committed"]:
            StaffActionLog.objects.create(
                company=request.company, actor=request.user, actor_role_snapshot=request.role,
                target_collection="employee-monthly-hours", action=StaffActionLog.Action.CREATE,
                note=f"Nhập giờ công tháng từ Excel: {upload.name}",
                after={"created": result["created"], "updated": result["updated"], "errors": len(result["errors"])},
            )
        return Response(result)


class RankingTemplateView(_RankingBase):
    def get(self, request):
        res = HttpResponse(monthly_hours.template_bytes(request.company),
                           content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        res["Content-Disposition"] = 'attachment; filename="mau_gio_cong_thang.xlsx"'
        return res
