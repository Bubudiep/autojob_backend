"""Nội dung: tin tuyển dụng, hướng dẫn, tài liệu, liên hệ xe đưa đón.
PocketBase: recruitments, guides, guide_documents, transport_contacts.
"""

from django.conf import settings
from django.db import models

from apps.companies.models import CompanyFile, TenantModel

User = settings.AUTH_USER_MODEL


class Recruitment(TenantModel):
    company_name = models.CharField(max_length=255, blank=True)
    area = models.CharField(max_length=255, blank=True)
    images = models.ManyToManyField(CompanyFile, related_name="+", blank=True)
    map_url = models.URLField(max_length=1000, blank=True)
    interview_time = models.CharField(max_length=255, blank=True)
    genders = models.JSONField(default=list, blank=True, help_text='["male","female"]')
    salary_base = models.CharField(max_length=255, blank=True)
    allowance = models.CharField(max_length=500, blank=True)
    short_term_salary = models.TextField(blank=True)
    bonus_other = models.TextField(blank=True)
    documents = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    introduction = models.TextField(blank=True)
    admin_phone = models.CharField(max_length=50, blank=True)
    recruitment_deadline = models.CharField(max_length=255, blank=True)
    production_qc = models.CharField(max_length=20, choices=[("both", "Cả hai"), ("production", "Sản xuất"), ("qc", "QC")], blank=True)
    production_qc_note = models.CharField(max_length=500, blank=True)
    work_posture = models.CharField(max_length=20, choices=[("both", "Cả hai"), ("sitting", "Ngồi"), ("standing", "Đứng")], blank=True)
    environment = models.CharField(
        max_length=20, choices=[("both", "Cả hai"), ("clean_room", "Phòng sạch"), ("normal_room", "Thường")], blank=True
    )
    employment_type = models.CharField(max_length=20, choices=[("official", "Chính thức"), ("temporary", "Thời vụ")], blank=True)
    is_active = models.BooleanField(default=True)

    class Meta(TenantModel.Meta):
        ordering = ("-created_at",)
        verbose_name = "Tin tuyển dụng"


class Guide(TenantModel):
    title = models.CharField(max_length=255)
    icon = models.CharField(max_length=100, blank=True)
    content = models.TextField(blank=True)
    font_size = models.PositiveSmallIntegerField(null=True, blank=True)
    order = models.IntegerField(default=0)
    target_type = models.CharField(
        max_length=20, choices=[("all", "Tất cả"), ("users", "Người dùng"), ("factories", "Nhà máy")], default="all"
    )
    target_users = models.JSONField(null=True, blank=True)
    target_factories = models.JSONField(null=True, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("order", "title")
        verbose_name = "Hướng dẫn"


class GuideDocument(TenantModel):
    title = models.CharField(max_length=255)
    description = models.TextField(blank=True)
    files = models.ManyToManyField(CompanyFile, related_name="+", blank=True)
    order = models.IntegerField(default=0)

    class Meta(TenantModel.Meta):
        ordering = ("order", "title")
        verbose_name = "Tài liệu hướng dẫn"


class TransportContact(TenantModel):
    title = models.CharField(max_length=255)
    phone = models.CharField(max_length=50)
    run_time = models.CharField(max_length=255, blank=True)
    carrier_name = models.CharField(max_length=255, blank=True)
    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    edited_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta(TenantModel.Meta):
        verbose_name = "Liên hệ xe đưa đón"
