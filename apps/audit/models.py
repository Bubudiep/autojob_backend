"""Nhật ký thao tác staff/admin. PocketBase: staff_action_logs."""

from django.conf import settings
from django.db import models

from apps.companies.models import TenantModel

User = settings.AUTH_USER_MODEL


class StaffActionLog(TenantModel):
    class Action(models.TextChoices):
        CREATE = "create", "Tạo"
        UPDATE = "update", "Sửa"
        DELETE = "delete", "Xoá"
        EXPORT = "export", "Xuất file"
        IMPORT = "import", "Nhập file"
        REPORT_ADVANCE = "report_advance", "Báo ứng"
        REPORT_LEAVE = "report_leave", "Báo nghỉ"
        REPORT_JOIN = "report_join", "Báo đi làm"
        UPDATE_BANK = "update_bank", "Cập nhật STK"
        CHECK_PAYROLL = "check_payroll", "Xem lương"
        RESTORE = "restore", "Khôi phục"
        PURGE = "purge", "Xoá vĩnh viễn"
        VIEW_PERSONAL = "view_personal", "Xem dữ liệu cá nhân"
        ERASE_PERSONAL = "erase_personal", "Xoá dữ liệu cá nhân"

    actor = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")
    actor_role_snapshot = models.CharField(max_length=20)
    target_user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    target_collection = models.CharField(max_length=100)
    target_record = models.CharField(max_length=64, blank=True)
    action = models.CharField(max_length=30, choices=Action.choices)
    before = models.JSONField(null=True, blank=True)
    after = models.JSONField(null=True, blank=True)
    note = models.TextField(blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("-created_at",)
        indexes = [models.Index(fields=("company", "-created_at")), models.Index(fields=("actor", "-created_at"))]
        verbose_name = "Nhật ký thao tác"
