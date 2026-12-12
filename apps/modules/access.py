"""Chặn API của app bị tắt cho công ty.

Mỗi API khai báo danh sách app dùng nó; API mở khi **ít nhất một** app trong danh sách đang bật
cho công ty (dữ liệu dùng chung như người lao động, nhà máy được nhiều app cần tới).
API không có trong bảng = luôn mở (tài khoản cá nhân, workspace, cấu hình chung...).

Chỉ xét app bật/tắt theo công ty; còn vai trò nào được đọc/ghi gì vẫn do ResourcePermission quyết định.
Thêm resource / API mới cho 1 app: thêm dòng vào RESOURCE_APPS (hoặc đặt `required_apps` trên view).
"""

from rest_framework.permissions import BasePermission

from .services import company_app_rows

# key resource (apps/api/resources.py) → các app dùng nó
RESOURCE_APPS: dict[str, tuple[str, ...]] = {
    # Lao động & nhà máy
    "workers": ("workers", "employment", "attendance", "advances", "salary-holds", "notebook"),
    "cccd-versions": ("workers",),
    "factories": ("factories", "employment", "salary-holds"),
    "factory-managers": ("factories",),
    "recruitment-entities": ("factories", "employment"),
    "recruitment-areas": ("factories",),
    "employment-histories": ("employment", "salary-holds"),
    # Công & lương
    "attendance-records": ("attendance",),
    "attendance-batches": ("payroll",),
    "attendance-items": ("payroll",),
    "salary-batches": ("payroll",),
    "salary-items": ("payroll",),
    "advances": ("advances",),
    "salary-holds": ("salary-holds",),
    "employee-monthly-hours": ("rankings",),
    # Yêu cầu
    "approval-requests": ("approvals",),
    "approval-responses": ("approvals",),
    "complaints": ("complaints",),
    # Thông tin
    "recruitments": ("recruitment",),
    "guides": ("guides",),
    "guide-documents": ("guides",),
    "transport-contacts": ("guides",),
    "chat-rooms": ("chat",),
    "chat-room-members": ("chat",),
    "chat-join-requests": ("chat",),
    "chat-messages": ("chat",),
    # Văn phòng
    "notebook-categories": ("notebook",),
    "notebook-entries": ("notebook",),
    "work-progress-tabs": ("work-progress",),
    "work-progress-statuses": ("work-progress",),
    "work-progress-tasks": ("work-progress",),
    # Hệ thống
    "action-logs": ("action-logs",),
    "members": ("members", "employment", "factories", "action-logs"),
    "files": ("files", "workers", "approvals", "guides", "recruitment"),
    "settings": ("settings",),
    "trash": ("action-logs",),  # mục Đã xoá nằm trong app Nhật ký thao tác
}


def enabled_app_keys(request) -> set[str]:
    """App đang bật cho công ty của request (tính 1 lần / request)."""
    cached = getattr(request, "_enabled_app_keys", None)
    if cached is None:
        cached = {r["app"].key for r in company_app_rows(request.company) if r["enabled"]}
        request._enabled_app_keys = cached
    return cached


def required_apps(view) -> tuple[str, ...] | None:
    explicit = getattr(view, "required_apps", None)
    if explicit is not None:
        return tuple(explicit)
    resource = getattr(view, "resource", None)
    return RESOURCE_APPS.get(resource.key) if resource is not None else None


class AppEnabled(BasePermission):
    """Đặt sau HasCompanyAccess (cần request.company)."""

    message = "Ứng dụng này chưa được bật cho công ty của bạn."

    def has_permission(self, request, view):
        apps = required_apps(view)
        if not apps:
            return True
        return bool(enabled_app_keys(request) & set(apps))
