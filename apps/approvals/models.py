"""Phê duyệt & khiếu nại. PocketBase: approval_requests, approval_responses, complaints."""

from django.conf import settings
from django.db import models

from apps.companies.models import CompanyFile, TenantModel
from apps.core.fields import money
from apps.workforce.models import Worker

User = settings.AUTH_USER_MODEL


class ApprovalRequest(TenantModel):
    class Status(models.TextChoices):
        PENDING = "pending", "Chờ duyệt"
        APPROVED = "approved", "Đã duyệt"
        REJECTED = "rejected", "Từ chối"
        COMPLETED = "completed", "Hoàn tất"

    title = models.CharField(max_length=255)
    content = models.TextField(blank=True)
    amount = money()
    creator = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    admins = models.ManyToManyField(User, related_name="+", blank=True)
    images = models.ManyToManyField(CompanyFile, related_name="+", blank=True)
    excel_files = models.ManyToManyField(CompanyFile, related_name="+", blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.PENDING)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("-created_at",)
        verbose_name = "Yêu cầu phê duyệt"


class ApprovalResponse(TenantModel):
    request = models.ForeignKey(ApprovalRequest, on_delete=models.CASCADE, related_name="responses")
    admin = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    status = models.CharField(
        max_length=20,
        choices=[("pending", "Chờ"), ("approved", "Đồng ý"), ("rejected", "Từ chối")],
        default="pending",
    )
    note = models.TextField(blank=True)
    responded_at = models.DateTimeField(null=True, blank=True)

    class Meta(TenantModel.Meta):
        verbose_name = "Phản hồi phê duyệt"


class Complaint(TenantModel):
    worker = models.ForeignKey(Worker, on_delete=models.SET_NULL, null=True, blank=True, related_name="complaints")
    type = models.CharField(max_length=20, choices=[("complaint", "Khiếu nại"), ("advance", "Ứng lương")], default="complaint")
    content = models.TextField(blank=True)
    advance_amount = money()
    status = models.CharField(
        max_length=20,
        choices=[("pending", "Chờ xử lý"), ("accepted", "Chấp nhận"), ("rejected", "Từ chối")],
        default="pending",
    )
    full_name = models.CharField(max_length=255, blank=True)
    company_name = models.CharField(max_length=255, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    admin_note = models.TextField(blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("-created_at",)
        verbose_name = "Khiếu nại"
