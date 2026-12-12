from rest_framework.permissions import SAFE_METHODS, BasePermission

from apps.accounts.models import User
from apps.companies.tenancy import ADMIN_ROLES, is_company_admin  # noqa: F401  (re-export)


class ResourcePermission(BasePermission):
    """Áp quy tắc vai trò khai báo trong `Resource` (xem resources.py). Chạy sau HasCompanyAccess."""

    message = "Vai trò của bạn không được phép thực hiện thao tác này."

    def has_permission(self, request, view):
        res = view.resource
        role = request.role
        admin = role in ADMIN_ROLES

        if res.admin_only and not admin:
            return False
        if request.method in SAFE_METHODS:
            if role == User.Role.WORKER:
                return res.public or res.worker_path is not None
            return True
        if admin:
            return True
        if res.admin_write:
            return False
        if role == User.Role.STAFF:
            return not (res.staff_no_delete and request.method == "DELETE")
        # worker: chỉ được tạo mới ở resource cho phép
        return res.worker_writable and request.method == "POST"
