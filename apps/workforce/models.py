"""Lao động, nhà máy, đơn vị tuyển, lịch sử đi làm, CCCD.

Ánh xạ PocketBase: users(role=user) → Worker, factories, factory_managers, recruitment_entities,
recruitment_areas, employment_histories, cccd_versions.
"""

from django.conf import settings
from django.db import models

from apps.companies.models import CompanyFile, TenantModel
from apps.core.fields import ACTIVE_STATUS, hours, money
from apps.core.indexes import trigram

User = settings.AUTH_USER_MODEL


class Worker(TenantModel):
    class Gender(models.TextChoices):
        MALE = "Nam", "Nam"
        FEMALE = "Nữ", "Nữ"
        OTHER = "Khác", "Khác"

    class Approval(models.TextChoices):
        PENDING = "pending", "Chờ duyệt"
        APPROVED = "approved", "Đã duyệt"
        REJECTED = "rejected", "Từ chối"

    user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="worker_profiles")
    uid = models.CharField("Mã UID", max_length=30, blank=True, db_index=True)
    employee_code = models.CharField("Mã NV", max_length=50, blank=True, db_index=True)
    full_name = models.CharField("Họ tên", max_length=255, blank=True)
    phone = models.CharField(max_length=20, blank=True, db_index=True)
    email = models.EmailField(blank=True)
    gender = models.CharField(max_length=10, choices=Gender.choices, blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    address = models.CharField(max_length=500, blank=True)
    cccd = models.CharField("Số CCCD", max_length=20, blank=True, db_index=True)
    cccd_issue_date = models.DateField(null=True, blank=True)
    # Ngân hàng
    bank_name = models.CharField(max_length=255, blank=True)
    bank_account_number = models.CharField(max_length=50, blank=True)
    bank_account_name = models.CharField(max_length=255, blank=True)
    bank_account_note = models.TextField(blank=True)
    bank_info = models.JSONField(null=True, blank=True)
    bank_info_status = models.CharField(max_length=20, choices=Approval.choices, blank=True)
    # Lương cơ bản / phụ cấp mặc định
    lcb = money(verbose_name="Lương cơ bản")
    chuyen_can = money(verbose_name="Chuyên cần")
    doi_song = money(verbose_name="Đời sống")
    tham_nien = money(verbose_name="Thâm niên")
    default_hc_hours = hours()
    default_ot_hours = hours()
    attendance_cutoff_day = models.PositiveSmallIntegerField(null=True, blank=True)
    # Trạng thái
    approval_status = models.CharField(max_length=20, choices=Approval.choices, default=Approval.APPROVED)
    status = models.CharField(max_length=20, choices=[("active", "Hoạt động"), ("disabled", "Khoá")], default="active")
    chat_blocked = models.BooleanField(default=False)
    company_text = models.CharField("Công ty (text cũ)", max_length=255, blank=True)
    extra = models.JSONField(null=True, blank=True, help_text="Dữ liệu cũ chưa có cột riêng (rows, summary, ...)")

    class Meta(TenantModel.Meta):
        ordering = ("full_name",)
        indexes = [
            models.Index(fields=("company", "full_name")),
            trigram("worker_trgm_name", "full_name"),
            trigram("worker_trgm_uid", "uid"),
            trigram("worker_trgm_code", "employee_code"),
            trigram("worker_trgm_phone", "phone"),
            trigram("worker_trgm_cccd", "cccd"),
        ]
        verbose_name = "Người lao động"
        verbose_name_plural = "Người lao động"

    def __str__(self):
        return self.full_name or self.uid or f"Worker {self.pk}"


class CccdVersion(TenantModel):
    worker = models.ForeignKey(Worker, on_delete=models.CASCADE, null=True, related_name="cccd_versions")
    cccd_number = models.CharField(max_length=20)
    front_image = models.ForeignKey(CompanyFile, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    back_image = models.ForeignKey(CompanyFile, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    is_current = models.BooleanField(default=False)
    note = models.TextField(blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("-created_at",)
        verbose_name = "Phiên bản CCCD"


class Factory(TenantModel):
    code = models.CharField(max_length=50, blank=True)
    name = models.CharField(max_length=255)
    address = models.CharField(max_length=500, blank=True)
    hotline = models.CharField(max_length=50, blank=True)
    attendance_cutoff_day = models.PositiveSmallIntegerField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=ACTIVE_STATUS, default="active")
    note = models.TextField(blank=True)
    advance_limit = money()

    class Meta(TenantModel.Meta):
        ordering = ("name",)
        verbose_name = "Nhà máy"
        verbose_name_plural = "Nhà máy"

    def __str__(self):
        return self.name


class FactoryManager(TenantModel):
    factory = models.ForeignKey(Factory, on_delete=models.CASCADE, related_name="managers")
    staff = models.ForeignKey(User, on_delete=models.CASCADE, related_name="managed_factories")
    active_from = models.DateField(null=True, blank=True)
    active_to = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=ACTIVE_STATUS, default="active")
    note = models.TextField(blank=True)

    class Meta(TenantModel.Meta):
        verbose_name = "Quản lý nhà máy"


class RecruitmentEntity(TenantModel):
    """Nhà chính / đối tác tuyển dụng."""

    name = models.CharField(max_length=255)
    address = models.CharField(max_length=500, blank=True)
    hotline = models.CharField(max_length=50, blank=True)
    note = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=ACTIVE_STATUS, default="active")
    legacy_user_id = models.CharField(max_length=32, blank=True)
    legacy_username = models.CharField(max_length=150, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("name",)
        verbose_name = "Đơn vị tuyển dụng"

    def __str__(self):
        return self.name


class RecruitmentArea(TenantModel):
    name = models.CharField(max_length=255)
    note = models.TextField(blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("name",)
        verbose_name = "Khu vực tuyển dụng"


class EmploymentHistory(TenantModel):
    class Status(models.TextChoices):
        WORKING = "working", "Đang làm"
        LEFT = "left", "Đã nghỉ"

    worker = models.ForeignKey(Worker, on_delete=models.CASCADE, related_name="employment_histories")
    factory = models.ForeignKey(Factory, on_delete=models.PROTECT, related_name="employment_histories")
    main_house = models.ForeignKey(
        RecruitmentEntity, on_delete=models.PROTECT, null=True, blank=True, related_name="main_house_histories"
    )
    recruiter_staff = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="recruited_histories"
    )
    recruiter_partner = models.ForeignKey(
        RecruitmentEntity, on_delete=models.SET_NULL, null=True, blank=True, related_name="partner_histories"
    )
    cccd_version = models.ForeignKey(CccdVersion, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    uid = models.CharField(max_length=30, blank=True, db_index=True)
    employee_code = models.CharField(max_length=50, blank=True)
    join_date = models.DateField()
    leave_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.WORKING)
    note = models.TextField(blank=True)
    # Snapshot thông tin NLĐ tại thời điểm vào làm
    worker_name_snapshot = models.CharField(max_length=255, blank=True)
    worker_cccd_snapshot = models.CharField(max_length=20, blank=True)
    worker_tax_code_snapshot = models.CharField(max_length=30, blank=True)
    worker_address_snapshot = models.CharField(max_length=500, blank=True)
    worker_date_of_birth_snapshot = models.DateField(null=True, blank=True)
    hometown_snapshot = models.CharField(max_length=255, blank=True)
    cccd_issue_date = models.DateField(null=True, blank=True)
    legacy_ref = models.CharField(max_length=255, blank=True)
    accumulated_seniority_days = models.PositiveIntegerField("Thâm niên cộng dồn (ngày)", default=0)

    class Meta:
        ordering = ("-join_date", "-created_at")
        indexes = [
            models.Index(fields=("company", "factory", "employee_code", "-join_date"), name="emphist_lookup_join"),
            models.Index(fields=("worker", "-join_date"), name="emphist_worker_latest"),
            models.Index(fields=("company", "-join_date", "-created_at"), name="emphist_company_join"),
            models.Index(fields=("company", "status", "-join_date"), name="emphist_company_status"),
            trigram("emphist_trgm_name", "worker_name_snapshot"),
            trigram("emphist_trgm_code", "employee_code"),
            trigram("emphist_trgm_uid", "uid"),
            trigram("emphist_trgm_cccd", "worker_cccd_snapshot"),
        ]
        constraints = [
            *TenantModel.Meta.constraints,
            models.UniqueConstraint(
                fields=("worker",), condition=models.Q(status="working"), name="emphist_one_working"
            ),
        ]
        verbose_name = "Lịch sử đi làm"
        verbose_name_plural = "Lịch sử đi làm"
