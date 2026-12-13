"""Chấm công, bảng lương, tạm ứng, giữ lương.

Ánh xạ PocketBase: attendance, check_attendance_batches/items, check_salary_batches/items,
advances, salary_holds.
"""

from django.conf import settings
from django.db import models

from apps.companies.models import CompanyFile, TenantModel
from apps.core.fields import hours, money
from apps.core.indexes import trigram
from apps.workforce.models import EmploymentHistory, Factory, Worker

User = settings.AUTH_USER_MODEL


class AttendanceRecord(TenantModel):
    """Chấm công theo ngày do NLĐ tự ghi (collection `attendance`)."""

    worker = models.ForeignKey(Worker, on_delete=models.CASCADE, related_name="attendance_records")
    date = models.DateField()
    shift = models.CharField(max_length=10, choices=[("day", "Ca ngày"), ("night", "Ca đêm")], default="day")
    is_holiday = models.BooleanField(default=False)
    is_sunday = models.BooleanField(default=False)
    hc_hours = hours()
    ot_hours = hours()
    note = models.TextField(blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("-date",)
        indexes = [models.Index(fields=("worker", "-date")),
                   models.Index(fields=("company", "-date"), name="attrec_company_date")]
        verbose_name = "Chấm công ngày"


class ImportBatch(TenantModel):
    month = models.CharField("Tháng (YYYY-MM)", max_length=7, db_index=True)
    round_no = models.PositiveSmallIntegerField(default=1)
    note = models.TextField(blank=True)
    total_users = models.PositiveIntegerField(default=0)
    total_rows = models.PositiveIntegerField(default=0)
    source_file = models.ForeignKey(CompanyFile, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")

    class Meta(TenantModel.Meta):
        abstract = True
        ordering = ("-month", "-round_no")


class AttendanceBatch(ImportBatch):
    class Meta(ImportBatch.Meta):
        verbose_name = "Đợt check công"


class AttendanceItem(TenantModel):
    batch = models.ForeignKey(AttendanceBatch, on_delete=models.CASCADE, null=True, related_name="items")
    worker = models.ForeignKey(Worker, on_delete=models.CASCADE, null=True, related_name="attendance_items")
    month = models.CharField(max_length=7, db_index=True)
    round_no = models.PositiveSmallIntegerField(default=1)
    rows = models.JSONField(null=True, blank=True)
    summary = models.JSONField(null=True, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("-month", "-round_no")
        indexes = [models.Index(fields=("company", "-month", "-round_no"), name="attitem_company_month")]
        verbose_name = "Check công NLĐ"


class SalaryBatch(ImportBatch):
    class Meta(ImportBatch.Meta):
        verbose_name = "Đợt check lương"


class SalaryItem(TenantModel):
    batch = models.ForeignKey(SalaryBatch, on_delete=models.CASCADE, null=True, related_name="items")
    worker = models.ForeignKey(Worker, on_delete=models.CASCADE, null=True, related_name="salary_items")
    month = models.CharField(max_length=7, db_index=True)
    round_no = models.PositiveSmallIntegerField(default=1)
    personal = models.JSONField(null=True, blank=True)
    wage_lines = models.JSONField(null=True, blank=True)
    allowance_lines = models.JSONField(null=True, blank=True)
    deduction_lines = models.JSONField(null=True, blank=True)
    totals = models.JSONField(null=True, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("-month", "-round_no")
        indexes = [models.Index(fields=("company", "-month", "-round_no"), name="salitem_company_month")]
        verbose_name = "Check lương NLĐ"


class Advance(TenantModel):
    """Tạm ứng — luồng: NLĐ/staff báo → người tuyển duyệt → admin duyệt → giải ngân."""

    class Status(models.TextChoices):
        PENDING = "pending", "Chờ duyệt"
        RECRUITER_APPROVED = "recruiter_approved", "Người tuyển đã duyệt"
        ACCEPTED = "accepted", "Đã duyệt"
        REJECTED = "rejected", "Từ chối"

    worker = models.ForeignKey(Worker, on_delete=models.SET_NULL, null=True, blank=True, related_name="advances")
    amount = money()
    status = models.CharField(max_length=30, choices=Status.choices, default=Status.PENDING)
    employee_code = models.CharField(max_length=50, blank=True)
    full_name = models.CharField(max_length=255, blank=True)
    company_name = models.CharField(max_length=255, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    reason = models.TextField(blank=True)
    join_date = models.DateField(null=True, blank=True)
    requested_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    recruiter = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    recruiter_note = models.TextField(blank=True)
    admin_note = models.TextField(blank=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    # Ngân hàng nhận tiền
    bank_name = models.CharField(max_length=255, blank=True)
    bank_account_number = models.CharField(max_length=50, blank=True)
    bank_account_name = models.CharField(max_length=255, blank=True)
    payout_method = models.CharField(
        max_length=20, choices=[("bank_transfer", "Chuyển khoản"), ("cash", "Tiền mặt")], blank=True
    )
    disbursed = models.BooleanField(default=False)
    disbursed_at = models.DateTimeField(null=True, blank=True)
    # Thu hồi
    recovery_status = models.CharField(
        max_length=20,
        choices=[("none", "Chưa"), ("recovered", "Đã thu hồi"), ("unrecoverable", "Không thu hồi được")],
        default="none",
    )
    recovery_note = models.TextField(blank=True)
    recovered_at = models.DateTimeField(null=True, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("-created_at",)
        indexes = [
            models.Index(fields=("company", "status", "-created_at")),
            models.Index(fields=("company", "-created_at"), name="advance_company_created"),
            trigram("advance_trgm_name", "full_name"),
            trigram("advance_trgm_code", "employee_code"),
            trigram("advance_trgm_phone", "phone"),
        ]
        verbose_name = "Tạm ứng"
        verbose_name_plural = "Tạm ứng"


class SalaryHold(TenantModel):
    class Status(models.TextChoices):
        RECEIVED = "received", "Đã nhận"
        APPROVED = "approved", "Đã duyệt"
        REJECTED = "rejected", "Từ chối"
        DISBURSED = "disbursed", "Đã chi"
        CANCELLED = "cancelled", "Đã huỷ"

    worker = models.ForeignKey(Worker, on_delete=models.PROTECT, related_name="salary_holds")
    employment_history = models.ForeignKey(EmploymentHistory, on_delete=models.PROTECT, related_name="salary_holds")
    staff = models.ForeignKey(User, on_delete=models.PROTECT, related_name="+")
    factory = models.ForeignKey(Factory, on_delete=models.PROTECT, related_name="+")
    worker_name = models.CharField(max_length=255)
    employee_code = models.CharField(max_length=50, blank=True)
    company_name = models.CharField(max_length=255)
    staff_bank_name = models.CharField(max_length=255)
    staff_bank_account_number = models.CharField(max_length=50)
    staff_bank_account_name = models.CharField(max_length=255)
    amount = money()
    content = models.TextField()
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.RECEIVED)
    approved_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    rejected_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    rejected_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=1000, blank=True)
    disbursed_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    disbursed_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta(TenantModel.Meta):
        ordering = ("-created_at",)
        indexes = [models.Index(fields=("company", "-created_at"), name="salhold_company_created")]
        verbose_name = "Giữ lương"
        verbose_name_plural = "Giữ lương"

class EmployeeMonthlyHours(TenantModel):
    """Số giờ HC / TC của một lần đi làm theo tháng (nhập Excel) — dùng xếp hạng giờ công (AJ-303 / AJ-502)."""

    employment_history = models.ForeignKey(EmploymentHistory, on_delete=models.CASCADE, related_name="monthly_hours")
    month = models.CharField("Tháng (YYYY-MM)", max_length=7, db_index=True)
    regular_hours = models.DecimalField("Giờ HC", max_digits=8, decimal_places=2, default=0)
    overtime_hours = models.DecimalField("Giờ TC", max_digits=8, decimal_places=2, default=0)

    class Meta(TenantModel.Meta):
        ordering = ("-month",)
        indexes = [models.Index(fields=("company", "month"), name="monthhours_company_month")]
        constraints = [
            models.UniqueConstraint(fields=("employment_history", "month"), name="uniq_monthly_hours_history_month"),
        ]
        verbose_name = "Giờ công tháng"
        verbose_name_plural = "Giờ công tháng"
