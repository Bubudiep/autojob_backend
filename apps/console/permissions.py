from rest_framework.permissions import BasePermission

from apps.accounts.clients import PLATFORM, request_kind_ok


class IsPlatformAdmin(BasePermission):
    """Chỉ quản trị nền tảng AutoJob (user không thuộc công ty nào, is_staff/is_superuser)."""

    message = "Chỉ quản trị nền tảng mới truy cập được."

    def has_permission(self, request, view):
        user = request.user
        return bool(user and user.is_authenticated and user.is_platform_admin and request_kind_ok(request, PLATFORM))
