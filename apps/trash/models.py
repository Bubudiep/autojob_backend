"""Mục "Đã xoá": mọi bản ghi bị xoá qua API được chụp lại (kèm dữ liệu xoá dây chuyền) để admin kiểm tra / khôi phục.

Staff, NLĐ không xem được. Xem apps/trash/services.py.
"""

from django.conf import settings
from django.db import models

from apps.companies.models import CompanyOwnedModel


class DeletedRecord(CompanyOwnedModel):
    collection = models.CharField("Loại dữ liệu", max_length=100, db_index=True)  # key resource, vd "workers"
    model_label = models.CharField(max_length=100)  # vd "workforce.worker"
    object_pk = models.CharField(max_length=64)
    title = models.CharField("Tên bản ghi", max_length=500, blank=True)
    # Toàn bộ bản ghi bị xoá theo thứ tự tạo lại được (cha trước con), dạng django serializer "python"
    snapshot = models.JSONField(default=list)
    # Khoá ngoại bị đặt NULL khi xoá (on_delete=SET_NULL) → đặt lại khi khôi phục: [{model, pk, field, value}]
    nulled = models.JSONField(default=list, blank=True)
    # File trên đĩa còn giữ lại (CompanyFile) — xoá hẳn khi dọn thùng rác
    files = models.JSONField(default=list, blank=True)
    related_count = models.PositiveIntegerField("Số bản ghi kèm theo", default=0)
    deleted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    deleted_by_role = models.CharField(max_length=20, blank=True)
    restored_at = models.DateTimeField(null=True, blank=True)
    restored_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ("-created_at",)
        indexes = [models.Index(fields=("company", "-created_at"))]
        verbose_name = "Bản ghi đã xoá"
        verbose_name_plural = "Đã xoá"

    def __str__(self):
        return f"{self.collection} #{self.object_pk} {self.title}"
