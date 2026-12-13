from django.conf import settings
from django.core.validators import RegexValidator
from django.db import models
from django.db.models import Sum
from django.utils import timezone

from apps.core.models import TimeStampedModel

from .storage import FILE_CATEGORIES, branding_upload_to, company_root, company_upload_to, generate_company_key

company_code_validator = RegexValidator(
    r"^[a-z0-9]+(?:-[a-z0-9]+)*$",
    "Mã công ty chỉ gồm chữ thường không dấu, số và dấu gạch ngang (vd: hoang-long).",
)


class Plan(TimeStampedModel):
    """Gói dịch vụ bán cho công ty. Giới hạn để trống = không giới hạn."""

    code = models.SlugField("Mã gói", max_length=50, unique=True)
    name = models.CharField("Tên gói", max_length=255)
    description = models.TextField(blank=True)
    max_users = models.PositiveIntegerField("Số tài khoản tối đa", null=True, blank=True)
    max_storage_mb = models.PositiveIntegerField("Dung lượng tối đa (MB)", null=True, blank=True)
    max_workers = models.PositiveIntegerField("Số người lao động tối đa", null=True, blank=True)
    max_factories = models.PositiveIntegerField("Số nhà máy tối đa", null=True, blank=True)
    max_partners = models.PositiveIntegerField("Số nhà chính / đối tác tối đa", null=True, blank=True)
    price_per_month = models.DecimalField("Giá / tháng (VND)", max_digits=14, decimal_places=0, default=0)
    features = models.JSONField("Tính năng", default=list, blank=True)
    is_active = models.BooleanField(default=True)
    order = models.IntegerField(default=0)

    class Meta:
        ordering = ("order", "price_per_month")
        verbose_name = "Gói dịch vụ"
        verbose_name_plural = "Gói dịch vụ"

    def __str__(self):
        return self.name


class Company(TimeStampedModel):
    code = models.CharField(
        "Mã công ty",
        max_length=50,
        unique=True,
        validators=[company_code_validator],
        help_text="Dùng để đăng nhập và làm tên thư mục files/<code>. Không đổi sau khi tạo.",
    )
    api_key = models.CharField(
        "Company key", max_length=64, unique=True, default=generate_company_key, editable=False,
        help_text="Gửi trong header X-Company-Key khi gọi API.",
    )
    name = models.CharField("Tên công ty", max_length=255)
    short_name = models.CharField("Tên viết tắt", max_length=100, blank=True)
    tax_code = models.CharField("Mã số thuế", max_length=20, blank=True)
    representative = models.CharField("Người đại diện", max_length=255, blank=True)
    address = models.CharField("Địa chỉ", max_length=500, blank=True)
    phone = models.CharField("Điện thoại", max_length=50, blank=True)
    email = models.EmailField(blank=True)
    website = models.URLField(blank=True)
    description = models.TextField("Giới thiệu", blank=True)
    logo = models.ImageField(upload_to=branding_upload_to, max_length=500, blank=True)
    avatar = models.ImageField("Ảnh đại diện", upload_to=branding_upload_to, max_length=500, blank=True)
    background = models.ImageField("Ảnh nền", upload_to=branding_upload_to, max_length=500, blank=True)
    primary_color = models.CharField("Màu chủ đạo", max_length=20, blank=True)
    theme = models.JSONField(
        "Giao diện", default=dict, blank=True,
        help_text="Biến giao diện cho NewFrontend (xem apps/companies/theme.py).",
    )
    plan = models.ForeignKey(Plan, on_delete=models.SET_NULL, null=True, blank=True, related_name="companies")
    plan_started_at = models.DateField(null=True, blank=True)
    plan_expires_at = models.DateField(null=True, blank=True)
    max_users_override = models.PositiveIntegerField("Số tài khoản tối đa (ghi đè gói)", null=True, blank=True)
    max_storage_mb_override = models.PositiveIntegerField("Dung lượng tối đa MB (ghi đè gói)", null=True, blank=True)
    max_workers_override = models.PositiveIntegerField("Số người lao động tối đa (ghi đè gói)", null=True, blank=True)
    max_factories_override = models.PositiveIntegerField("Số nhà máy tối đa (ghi đè gói)", null=True, blank=True)
    max_partners_override = models.PositiveIntegerField("Số nhà chính / đối tác tối đa (ghi đè gói)", null=True, blank=True)
    is_active = models.BooleanField("Đang hoạt động", default=True)
    note = models.TextField("Ghi chú nội bộ", blank=True)

    class Meta:
        ordering = ("name",)
        verbose_name = "Công ty"
        verbose_name_plural = "Công ty"

    def __str__(self):
        return f"{self.name} ({self.code})"

    @property
    def files_dir(self):
        return company_root(self.code)

    @property
    def plan_expired(self) -> bool:
        """Gói đã hết hạn (dùng hết ngày plan_expires_at). Không đặt ngày hết hạn = không bao giờ hết."""
        return self.plan_expires_at is not None and self.plan_expires_at < timezone.localdate()

    # --- Hạn mức ---
    @property
    def max_users(self) -> int | None:
        if self.max_users_override is not None:
            return self.max_users_override
        return self.plan.max_users if self.plan else None

    def _limit(self, name: str) -> int | None:
        """Hạn mức `name` (max_workers / max_factories / max_partners): ghi đè của công ty > gói > không giới hạn."""
        override = getattr(self, f"{name}_override")
        if override is not None:
            return override
        return getattr(self.plan, name) if self.plan else None

    @property
    def max_workers(self) -> int | None:
        return self._limit("max_workers")

    @property
    def max_factories(self) -> int | None:
        return self._limit("max_factories")

    @property
    def max_partners(self) -> int | None:
        return self._limit("max_partners")

    @property
    def max_storage_bytes(self) -> int | None:
        mb = self.max_storage_mb_override
        if mb is None and self.plan:
            mb = self.plan.max_storage_mb
        return mb * 1024 * 1024 if mb is not None else None

    def storage_used_bytes(self) -> int:
        """Dung lượng file đã ghi nhận trong DB + ảnh thương hiệu."""
        files = CompanyFile.objects.filter(company=self).aggregate(total=Sum("size"))["total"] or 0
        branding = 0
        for f in (self.logo, self.avatar, self.background):
            if f:
                try:
                    branding += f.size
                except OSError:
                    pass
        return files + branding


class CompanyOwnedModel(TimeStampedModel):
    """Base cho mọi dữ liệu thuộc 1 công ty. Luôn lọc theo `company` khi truy vấn."""

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")

    class Meta:
        abstract = True


class TenantModel(CompanyOwnedModel):
    """CompanyOwnedModel + legacy_id (ID bản ghi PocketBase gốc) để import chạy lặp lại được."""

    legacy_id = models.CharField(max_length=32, blank=True, db_index=True, editable=False)

    class Meta:
        abstract = True
        constraints = [
            models.UniqueConstraint(
                fields=("company", "legacy_id"),
                condition=~models.Q(legacy_id=""),
                name="%(app_label)s_%(class)s_uniq_legacy",
            )
        ]


class CompanyFile(CompanyOwnedModel):
    category = models.CharField(
        max_length=20,
        choices=[(c, c) for c in FILE_CATEGORIES],
        default="documents",
    )
    file = models.FileField(upload_to=company_upload_to, max_length=500)
    original_name = models.CharField(max_length=255)
    size = models.PositiveBigIntegerField(default=0)
    content_type = models.CharField(max_length=100, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ("-created_at",)
        indexes = [models.Index(fields=("company", "category", "-created_at"))]
        verbose_name = "File"
        verbose_name_plural = "File"

    def __str__(self):
        return self.original_name


class CompanySettings(TenantModel):
    """Cài đặt nghiệp vụ riêng từng công ty (thay app_settings của PocketBase)."""

    company = models.OneToOneField(Company, on_delete=models.CASCADE, related_name="settings")
    display_name = models.CharField(max_length=255, blank=True)
    company_name = models.CharField(max_length=255, blank=True)
    slogan = models.CharField(max_length=255, blank=True)
    address = models.CharField(max_length=500, blank=True)
    hotline = models.CharField(max_length=50, blank=True)
    email = models.EmailField(blank=True)
    about = models.TextField(blank=True)
    logo = models.ForeignKey(CompanyFile, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    install_guide_images = models.ManyToManyField(CompanyFile, blank=True, related_name="+")
    advance_limit = models.DecimalField(max_digits=14, decimal_places=2, default=0)
    advance_rules = models.TextField(blank=True)
    account_code_prefix = models.CharField(max_length=20, blank=True)
    allow_advance_after_leave = models.BooleanField(default=False)
    advance_reporting_enabled = models.BooleanField(default=True)
    staff_employment_factory_scope = models.CharField(
        "Staff báo đi làm ở", max_length=20, default="assigned",
        choices=[("assigned", "Nhà máy mình quản lý"), ("all", "Mọi nhà máy")],
    )
    worker_create_managers_only = models.BooleanField(
        "Chỉ QLNM được thêm người lao động", default=False,
        help_text="Bật: nhân viên chỉ thêm được NLĐ khi đang quản lý ít nhất 1 nhà máy (chủ / quản trị vẫn thêm được).",
    )
    # Phạm vi xem của nhân viên (AJ-205): người mình tuyển / báo đi làm, người ở nhà máy mình quản lý
    staff_see_recruited = models.BooleanField("Nhân viên xem người mình tuyển", default=True)
    staff_see_managed_factories = models.BooleanField("Nhân viên xem người ở nhà máy mình quản lý", default=True)
    extra = models.JSONField(null=True, blank=True)

    class Meta:
        verbose_name = "Cài đặt công ty"
        verbose_name_plural = "Cài đặt công ty"


class UidCounter(TenantModel):
    class CounterType(models.TextChoices):
        USER = "user", "Tài khoản"
        EMPLOYMENT_HISTORY = "employment_history", "Lịch sử đi làm"

    counter_key = models.CharField(max_length=100)
    counter_type = models.CharField(max_length=30, choices=CounterType.choices)
    prefix = models.CharField(max_length=20, blank=True)
    period = models.CharField(max_length=20, blank=True)
    current_value = models.PositiveIntegerField(default=0)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    note = models.TextField(blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=("company", "counter_key"), name="uniq_uid_counter_key"),
        ]
