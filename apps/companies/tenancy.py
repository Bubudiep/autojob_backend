"""Phân quyền đa công ty.

Client gửi header `X-Company-Key: <company.api_key>` (lấy từ /api/me/ sau khi đăng nhập).
Server kiểm tra user đăng nhập thuộc đúng công ty đó, rồi gắn `request.company` và
`request.role`. Chỉ tài khoản của chính công ty đó, đi bằng token của app công ty (frontend/);
quản trị nền tảng chỉ vào được khi dùng token "chế độ quản trị" do app admin/ cấp cho đúng công ty đó
(`CompanyAccessGrant`) — khi đó có quyền owner.
ViewSet kế thừa `CompanyScopedViewSetMixin` sẽ tự lọc queryset và gán company khi tạo.
"""

from rest_framework.exceptions import ValidationError
from rest_framework.permissions import BasePermission, IsAuthenticated

from apps.accounts.clients import COMPANY, access_grant, request_kind_ok
from apps.accounts.forms import plan_expired_message
from apps.accounts.models import User

from .models import Company

COMPANY_HEADER = "X-Company-Key"
ADMIN_ROLES = {User.Role.OWNER, User.Role.ADMIN}


def resolve_company_role(user, key: str, token=None) -> tuple[Company | None, str | None]:
    company = Company.objects.select_related("plan").filter(api_key=key, is_active=True).first()
    if company is None or not user.is_active:
        return None, None
    if user.company_id == company.id:
        return company, user.role
    grant = access_grant(token)
    if grant and grant.company_id == company.id and user.is_platform_admin:
        return company, User.Role.OWNER  # chế độ quản trị nền tảng
    return None, None


class HasCompanyAccess(BasePermission):
    message = "Bạn không thuộc công ty này hoặc company key không hợp lệ."

    def has_permission(self, request, view):
        if not request.user or not request.user.is_authenticated:
            return False
        if not request_kind_ok(request, COMPANY):
            self.message = "Token này không dùng được cho API công ty."
            return False

        key = request.headers.get(COMPANY_HEADER, "").strip()
        if not key:
            raise ValidationError({"detail": f"Thiếu header {COMPANY_HEADER}."})

        company, role = resolve_company_role(request.user, key, request.auth)
        if company is None:
            return False
        # Gói hết hạn: chặn tài khoản của công ty; quản trị nền tảng (chế độ quản trị) vẫn vào được để xử lý
        if company.plan_expired and request.user.company_id == company.id:
            self.message = plan_expired_message(company)
            return False

        allowed_roles = getattr(view, "company_roles", None)
        if allowed_roles and role not in allowed_roles:
            self.message = "Vai trò của bạn không được phép thực hiện thao tác này."
            return False

        request.company = company
        request.role = role
        return True


def is_company_admin(request) -> bool:
    return getattr(request, "role", None) in ADMIN_ROLES


class CompanyScopedViewSetMixin:
    """Dùng cho mọi ViewSet có model kế thừa CompanyOwnedModel.

    Có thể đặt `company_roles = {"owner", "admin"}` trên view để giới hạn vai trò.
    """

    permission_classes = [IsAuthenticated, HasCompanyAccess]

    def get_queryset(self):
        return super().get_queryset().filter(company=self.request.company)

    def perform_create(self, serializer):
        serializer.save(company=self.request.company)
