from django.conf import settings
from django.db import models


class OpsAction(models.Model):
    """Nhật ký thao tác vận hành của quản trị nền tảng: cập nhật code, bật / tắt dịch vụ, phiên terminal."""

    class Kind(models.TextChoices):
        DEPLOY = "deploy", "Cập nhật"
        SERVICE = "service", "Dịch vụ"
        TERMINAL = "terminal", "Terminal"

    class Status(models.TextChoices):
        RUNNING = "running", "Đang chạy"
        SUCCESS = "success", "Thành công"
        FAILED = "failed", "Lỗi"

    kind = models.CharField(max_length=20, choices=Kind.choices)
    target = models.CharField(max_length=100)
    action = models.CharField(max_length=50, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RUNNING)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+")
    ip = models.GenericIPAddressField(null=True, blank=True)
    detail = models.TextField(blank=True)
    exit_code = models.IntegerField(null=True, blank=True)
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("-started_at",)
        verbose_name = "Thao tác vận hành"
        verbose_name_plural = "Thao tác vận hành"

    def __str__(self):
        return f"{self.kind}:{self.target}:{self.action} ({self.status})"
