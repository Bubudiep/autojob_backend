"""Tài khoản đa công ty.

- Mỗi User thuộc **đúng 1 công ty** (`company`), hoặc `company=None` nếu là quản trị nền tảng (bạn).
- `username` chỉ duy nhất **trong công ty** → 2 công ty có thể cùng có user "admin".
- Django cần 1 field duy nhất để đăng nhập → `login_id` = "<mã công ty>:<username>"
  (quản trị nền tảng: `login_id` = username). Tự tính khi save, không sửa tay.
- Thông tin cá nhân nằm ở `Profile` (1-1), tự tạo khi tạo user.
"""

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.contrib.auth.models import PermissionsMixin
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.db import models
from django.utils import timezone

from apps.core.models import TimeStampedModel


def make_login_id(company_code: str | None, username: str) -> str:
    username = username.strip().lower()
    return f"{company_code}:{username}" if company_code else username


class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, username, password=None, company=None, **extra):
        if not username:
            raise ValueError("Thiếu username")
        user = self.model(username=username.strip().lower(), company=company, **extra)
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save(using=self._db)
        return user

    def create_superuser(self, login_id, password=None, **extra):
        """`createsuperuser` hỏi login_id → dùng làm username của quản trị nền tảng."""
        extra.setdefault("is_staff", True)
        extra.setdefault("is_superuser", True)
        return self.create_user(username=login_id, password=password, company=None, role="", **extra)


class User(AbstractBaseUser, PermissionsMixin):
    class Role(models.TextChoices):
        OWNER = "owner", "Chủ công ty"
        ADMIN = "admin", "Quản trị"
        STAFF = "staff", "Nhân viên (NVTD / QLNM)"
        WORKER = "worker", "Người lao động"

    company = models.ForeignKey(
        "companies.Company", on_delete=models.PROTECT, null=True, blank=True, related_name="users",
        help_text="Để trống = quản trị nền tảng AutoJob",
    )
    username = models.CharField("Tên đăng nhập", max_length=150, validators=[UnicodeUsernameValidator()])
    login_id = models.CharField(max_length=255, unique=True, editable=False)
    role = models.CharField("Vai trò", max_length=20, choices=Role.choices, blank=True, default=Role.WORKER)
    full_name = models.CharField("Họ tên", max_length=255, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField("Số điện thoại", max_length=20, blank=True, db_index=True)
    must_change_password = models.BooleanField("Bắt đổi mật khẩu", default=False)
    is_active = models.BooleanField("Đang hoạt động", default=True)
    is_staff = models.BooleanField("Vào được Django admin", default=False)
    date_joined = models.DateTimeField(default=timezone.now)
    legacy_id = models.CharField(max_length=32, blank=True, db_index=True, editable=False)

    objects = UserManager()

    USERNAME_FIELD = "login_id"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS: list[str] = []

    class Meta:
        ordering = ("company", "username")
        constraints = [
            models.UniqueConstraint(fields=("company", "username"), name="uniq_user_company_username"),
            models.UniqueConstraint(
                fields=("company", "legacy_id"), condition=~models.Q(legacy_id=""), name="uniq_user_legacy"
            ),
        ]
        verbose_name = "Tài khoản"
        verbose_name_plural = "Tài khoản"

    def __str__(self):
        return self.login_id

    def save(self, *args, **kwargs):
        self.username = self.username.strip().lower()
        self.login_id = make_login_id(self.company.code if self.company_id else None, self.username)
        super().save(*args, **kwargs)

    @property
    def is_platform_admin(self) -> bool:
        return self.company_id is None and (self.is_superuser or self.is_staff)

    @property
    def display_name(self) -> str:
        return self.full_name or self.username

    def get_full_name(self):
        return self.display_name

    def get_short_name(self):
        return self.username


class Profile(TimeStampedModel):
    """Hồ sơ cá nhân của nhân viên (mọi vai trò)."""

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="profile")
    avatar = models.ForeignKey(
        "companies.CompanyFile", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    gender = models.CharField(max_length=10, choices=[("Nam", "Nam"), ("Nữ", "Nữ"), ("Khác", "Khác")], blank=True)
    date_of_birth = models.DateField(null=True, blank=True)
    address = models.CharField(max_length=500, blank=True)
    hometown = models.CharField(max_length=255, blank=True)
    cccd = models.CharField("Số CCCD", max_length=20, blank=True)
    cccd_issue_date = models.DateField(null=True, blank=True)
    position = models.CharField("Chức vụ", max_length=255, blank=True)
    department = models.CharField("Phòng ban", max_length=255, blank=True)
    bank_name = models.CharField(max_length=255, blank=True)
    bank_account_number = models.CharField(max_length=50, blank=True)
    bank_account_name = models.CharField(max_length=255, blank=True)
    note = models.TextField(blank=True)

    class Meta:
        verbose_name = "Hồ sơ cá nhân"
        verbose_name_plural = "Hồ sơ cá nhân"

    def __str__(self):
        return f"Hồ sơ {self.user}"


class CompanyAccessGrant(models.Model):
    """Một lượt quản trị nền tảng vào app công ty ở chế độ quản trị (quyền owner).

    App admin/ xin một mã dùng một lần (`code`, sống 2 phút) → mở app frontend/ → frontend đổi mã lấy
    access token của client frontend, chỉ dùng được cho đúng công ty này. Bản ghi giữ lại làm nhật ký.
    """

    admin = models.ForeignKey(User, on_delete=models.CASCADE, related_name="company_access_grants")
    company = models.ForeignKey("companies.Company", on_delete=models.CASCADE, related_name="admin_access_grants")
    code = models.CharField(max_length=64, unique=True)
    code_expires = models.DateTimeField()
    access_token = models.OneToOneField(
        "oauth2_provider.AccessToken", on_delete=models.SET_NULL, null=True, blank=True, related_name="company_grant"
    )
    exchanged_at = models.DateTimeField(null=True, blank=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)
        verbose_name = "Lượt vào công ty (quản trị nền tảng)"
        verbose_name_plural = "Lượt vào công ty (quản trị nền tảng)"

    def __str__(self):
        return f"{self.admin} → {self.company_id} ({self.created_at:%Y-%m-%d %H:%M})"
