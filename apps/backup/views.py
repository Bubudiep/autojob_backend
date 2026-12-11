import os

from django.http import StreamingHttpResponse
from django.utils import timezone
from rest_framework import serializers
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, JSONParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from apps.audit.models import StaffActionLog
from apps.companies.tenancy import ADMIN_ROLES, HasCompanyAccess

from .crypto import MIN_PASSWORD, BackupDecryptError
from .services import BackupError, export_company, restore_company


class CompanyAdminOnly(HasCompanyAccess):
    """Sao lưu / khôi phục: chủ công ty + quản trị công ty (kể cả quản trị nền tảng ở chế độ quản trị).

    Mọi lần xuất / khôi phục đều ghi nhật ký thao tác (StaffActionLog).
    """

    def has_permission(self, request, view):
        if not super().has_permission(request, view):
            return False
        if request.role not in ADMIN_ROLES:
            raise PermissionDenied("Chỉ chủ công ty hoặc quản trị công ty mới sao lưu / khôi phục được dữ liệu.")
        return True


class ExportSerializer(serializers.Serializer):
    password = serializers.CharField(min_length=MIN_PASSWORD, max_length=200, trim_whitespace=False)


class RestoreSerializer(serializers.Serializer):
    file = serializers.FileField()
    password = serializers.CharField(max_length=200, trim_whitespace=False)
    dry_run = serializers.BooleanField(default=True)


def _log(request, action, note, after=None):
    StaffActionLog.objects.create(
        company=request.company, actor=request.user, actor_role_snapshot=request.role,
        target_collection="backup", action=action, note=note, after=after,
    )


def _stream_and_delete(path, chunk=1024 * 1024):
    try:
        with open(path, "rb") as fh:
            while data := fh.read(chunk):
                yield data
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


class BackupExportView(APIView):
    """POST /api/backup/export/ {password} → tải file .ajbak (đã mã hoá bằng mật khẩu này)."""

    permission_classes = [IsAuthenticated, CompanyAdminOnly]
    parser_classes = [JSONParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "backup"

    def post(self, request):
        ser = ExportSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        path = export_company(request.company, ser.validated_data["password"])
        size = os.path.getsize(path)
        _log(request, StaffActionLog.Action.EXPORT, "Xuất backup dữ liệu công ty", {"bytes": size})
        name = f"autojob-{request.company.code}-{timezone.localtime():%Y%m%d-%H%M}.ajbak"
        res = StreamingHttpResponse(_stream_and_delete(path), content_type="application/octet-stream")
        res["Content-Disposition"] = f'attachment; filename="{name}"'
        res["Content-Length"] = str(size)
        res["Cache-Control"] = "no-store"
        return res


class BackupRestoreView(APIView):
    """POST /api/backup/restore/ (multipart: file, password, dry_run) → bù lại bản ghi / file đã bị xoá.

    dry_run mặc định True: chỉ kiểm tra + đếm. Gửi dry_run=false để ghi thật.
    """

    permission_classes = [IsAuthenticated, CompanyAdminOnly]
    parser_classes = [MultiPartParser, FormParser]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "backup"

    def post(self, request):
        ser = RestoreSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        data = ser.validated_data
        try:
            result = restore_company(request.company, data["file"], data["password"], dry_run=data["dry_run"])
        except (BackupError, BackupDecryptError) as exc:
            raise ValidationError({"detail": str(exc)}) from exc
        if not data["dry_run"]:
            _log(request, StaffActionLog.Action.IMPORT, "Khôi phục dữ liệu từ backup",
                 {k: result[k] for k in ("created_total", "existing", "skipped", "files_restored")})
        return Response(result)
