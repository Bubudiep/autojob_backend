"""Nhập Excel check công / check lương (chỉ owner / admin công ty).

POST /api/imports/<attendance|salary>/            multipart: file, month (YYYY-MM), note
GET  /api/imports/<attendance|salary>/template/?month=YYYY-MM   → file Excel mẫu
"""

import re

from django.http import Http404, HttpResponse
from django.utils import timezone
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.audit.models import StaffActionLog
from apps.companies.tenancy import HasCompanyAccess, is_company_admin
from apps.core.throttles import heavy_throttles
from apps.modules.access import AppEnabled

from . import excel_import, hour_stats, last_working_day, monthly_hours, salary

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
    throttle_classes = heavy_throttles()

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
    throttle_classes = heavy_throttles()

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


class IsStaffOrAdmin(HasCompanyAccess):
    message = "Chỉ nhân viên / quản trị công ty xem được thống kê giờ công."

    def has_permission(self, request, view):
        return super().has_permission(request, view) and request.role in ("owner", "admin", "staff")


class HourStatsView(APIView):
    """GET /api/hour-stats/?month=YYYY-MM — giờ công theo người tuyển (staff: chỉ người mình tuyển)."""

    permission_classes = [IsAuthenticated, IsStaffOrAdmin]

    def get(self, request):
        month = request.query_params.get("month") or timezone.localdate().strftime("%Y-%m")
        if not excel_import.MONTH_RE.match(month):
            return Response({"month": "Tháng phải có dạng YYYY-MM."}, status=400)
        staff = None if is_company_admin(request) else request.user
        return Response(hour_stats.build(request.company, month, staff_user=staff))


class LastWorkingDayView(APIView):
    """POST /api/tools/last-working-day/ (multipart) — công cụ tìm ngày công cuối từ bảng công Excel, không lưu gì.

    action=inspect: file, sheet? → danh sách sheet + 20 dòng đầu để chọn cột.
    action=process | export: file, sheet, layout, header_row, employee_code_column, employee_name_column?,
        date_column + hours_column (dọc) hoặc date_start_column + date_end_column (ngang) → kết quả / file Excel.
    """

    permission_classes = [IsAuthenticated, IsStaffOrAdmin]
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        upload, data = request.FILES.get("file"), request.data
        if upload is None:
            return Response({"file": "Chưa chọn file."}, status=400)
        action = data.get("action") or "inspect"
        if action == "inspect":
            return Response(last_working_day.inspect(upload, data.get("sheet") or None))
        results = last_working_day.process(upload, data.get("sheet") or "", data.get("layout") or "", data)
        if action == "export":
            base = re.sub(r"[^A-Za-z0-9_-]+", "_", re.sub(r"\.(xlsx|xlsm)$", "", upload.name, flags=re.I)) or "ket_qua"
            res = HttpResponse(last_working_day.export_bytes(results),
                               content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
            res["Content-Disposition"] = f'attachment; filename="Ngay_cong_cuoi_{base}.xlsx"'
            return res
        found = sum(1 for r in results if r["last_working_day"])
        return Response({"results": results, "total": len(results), "found": found, "empty": len(results) - found})

class SalaryEstimateView(APIView):
    """GET /api/salary-estimate/?month=YYYY-MM[&worker=<id>] — lương ước tính từ chấm công tự ghi (AJ-306).

    NLĐ: của chính mình. Staff: NLĐ trong phạm vi xem chấm công / lương. Quản trị: mọi NLĐ.
    """

    permission_classes = [IsAuthenticated, HasCompanyAccess, AppEnabled]
    required_apps = ("attendance",)

    def get(self, request):
        from apps.workforce.models import Worker
        from apps.workforce.scope import request_staff_scope

        month = request.query_params.get("month") or timezone.localdate().strftime("%Y-%m")
        if not excel_import.MONTH_RE.match(month):
            return Response({"month": "Tháng dạng YYYY-MM."}, status=400)
        workers = Worker.objects.filter(company=request.company)
        if request.role == "worker":
            worker = workers.filter(user=request.user).order_by("-created_at").first()
        else:
            worker_id = request.query_params.get("worker") or ""
            if not worker_id.isdigit():
                return Response({"worker": "Chọn người lao động."}, status=400)
            if request.role == "staff" and int(worker_id) not in request_staff_scope(request).payroll_workers:
                worker = None
            else:
                worker = workers.filter(pk=worker_id).first()
        if worker is None:
            raise Http404("Không tìm thấy hồ sơ người lao động.")
        year, mon = map(int, month.split("-"))
        return Response(salary.estimate(worker, year, mon))
