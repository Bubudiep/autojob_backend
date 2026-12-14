import mimetypes

from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, Http404
from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts.models import User
from apps.modules.access import RESOURCE_APPS, AppEnabled

from .models import Company, CompanyFile
from .serializers import CompanyFileSerializer, PublicCompanySerializer
from .tenancy import ADMIN_ROLES, CompanyScopedViewSetMixin, HasCompanyAccess

SAFE_INLINE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp", "application/pdf", "text/plain"}


class CompanyFileViewSet(
    CompanyScopedViewSetMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    mixins.CreateModelMixin,
    mixins.DestroyModelMixin,
    viewsets.GenericViewSet,
):
    """File của công ty hiện tại (header X-Company-Key). Lưu tại files/<code>/<category>/..."""

    queryset = CompanyFile.objects.select_related("uploaded_by")
    permission_classes = [IsAuthenticated, HasCompanyAccess, AppEnabled]
    required_apps = RESOURCE_APPS["files"]
    serializer_class = CompanyFileSerializer
    parser_classes = [MultiPartParser, FormParser]

    def get_queryset(self):
        qs = super().get_queryset()
        if self.request.role == User.Role.WORKER:
            # NLĐ chỉ thấy file mình tải lên + ảnh CCCD của chính mình — không xem / tải được file người khác
            from apps.workforce.models import CccdVersion

            own_cccd = CccdVersion.objects.filter(company=self.request.company, worker__user=self.request.user)
            ids = set(own_cccd.values_list("front_image_id", flat=True)) | set(own_cccd.values_list("back_image_id", flat=True))
            qs = qs.filter(Q(uploaded_by=self.request.user) | Q(pk__in=[i for i in ids if i]))
        category = self.request.query_params.get("category")
        return qs.filter(category=category) if category else qs

    def perform_destroy(self, instance):
        if self.request.role not in ADMIN_ROLES and instance.uploaded_by_id != self.request.user.id:
            raise PermissionDenied("Chỉ quản trị hoặc người tải lên mới xoá được file này.")
        from apps.audit.recorder import record
        from apps.trash.services import move_to_trash

        before, pk = self.get_serializer(instance).data, instance.pk
        with transaction.atomic():
            move_to_trash(self.request, "files", instance)  # vào mục Đã xoá, file trên đĩa giữ tới khi xoá vĩnh viễn
            record(self.request, "files", "delete", instance, before=before, record_id=pk)

    def perform_create(self, serializer):
        company = self.request.company
        limit = company.max_storage_bytes
        incoming = serializer.validated_data["file"].size
        if limit is not None and company.storage_used_bytes() + incoming > limit:
            raise ValidationError({"file": "Công ty đã dùng hết dung lượng của gói dịch vụ."})
        serializer.save(company=company, uploaded_by=self.request.user)

    @staticmethod
    def _log_cccd_image(request, obj):
        """AJ-604: ảnh CCCD là dữ liệu cá nhân → ghi ai đã xem."""
        from apps.audit.personal_data import log_access
        from apps.workforce.models import CccdVersion

        version = (CccdVersion.objects.filter(company=request.company).filter(Q(front_image=obj) | Q(back_image=obj))
                   .select_related("worker").first())
        if version is not None:
            log_access(request, version.worker, "cccd_image", version.pk)

    @action(detail=True, methods=["get"])
    def download(self, request, pk=None):
        obj = self.get_object()  # đã lọc theo công ty → không tải được file công ty khác
        if request.role != User.Role.WORKER:
            self._log_cccd_image(request, obj)
        try:
            fh = obj.file.open("rb")
        except FileNotFoundError as exc:
            raise Http404("File không còn trên ổ đĩa.") from exc
        # Chỉ hiển thị trực tiếp ảnh / PDF / text; loại khác (html, svg, js...) luôn tải về để không chạy được
        # trong origin của API (chống XSS qua file người dùng tải lên).
        ctype = (mimetypes.guess_type(obj.original_name)[0] or "").lower()
        inline = request.query_params.get("inline") in ("1", "true") and ctype in SAFE_INLINE_TYPES
        res = FileResponse(fh, as_attachment=not inline, filename=obj.original_name)
        res["X-Content-Type-Options"] = "nosniff"
        return res


# --- Công khai (trang đăng nhập cần biết tên / logo công ty) -------------------
class PublicCompanyView(APIView):
    """GET /api/public/companies/<code>/ → tên, khẩu hiệu, giới thiệu, logo, ảnh nền (không lộ api_key)."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, code):
        company = Company.objects.select_related("settings").filter(code=code.lower(), is_active=True).first()
        if company is None:
            raise Http404("Không tìm thấy công ty.")
        return Response(PublicCompanySerializer(company, context={"request": request}).data)


class PublicBrandingView(APIView):
    """GET /api/public/companies/<code>/<logo|avatar|background>/ → ảnh thương hiệu."""

    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, code, kind):
        if kind not in ("logo", "avatar", "background"):
            raise Http404()
        company = Company.objects.filter(code=code.lower()).first()
        image = getattr(company, kind, None) if company else None
        if not image:
            raise Http404()
        try:
            return FileResponse(image.open("rb"))
        except FileNotFoundError as exc:
            raise Http404() from exc
