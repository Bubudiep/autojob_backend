from django.db import models

from apps.companies.models import Company
from apps.core.models import TimeStampedModel


class AppModule(TimeStampedModel):
    """Một ứng dụng (mục menu) trong danh mục của nền tảng. Quản trị nền tảng thêm / sửa / mô tả."""

    key = models.SlugField("Mã app", max_length=50, unique=True,
                           help_text="Khớp với registry của NewFrontend (vd: workers). Không đổi sau khi tạo.")
    name = models.CharField("Tên app", max_length=100)
    description = models.TextField("Mô tả", blank=True)
    icon = models.CharField("Icon", max_length=60, blank=True, help_text="Tên icon react-icons/lu, vd: LuUsers")
    group = models.CharField("Nhóm mặc định", max_length=60, blank=True)
    roles = models.JSONField("Vai trò được dùng", default=list, blank=True, help_text="Rỗng = mọi vai trò")
    order = models.IntegerField("Thứ tự", default=0)
    is_core = models.BooleanField("App lõi (luôn bật)", default=False)
    is_default = models.BooleanField("Bật sẵn cho công ty", default=True)
    is_active = models.BooleanField("Đang cung cấp", default=True)

    class Meta:
        ordering = ("order", "name")
        verbose_name = "Ứng dụng"
        verbose_name_plural = "Ứng dụng"

    def __str__(self):
        return self.name


class CompanyApp(TimeStampedModel):
    """App mà một công ty dùng + cách hiện trên sidebar. Không có dòng → theo AppModule.is_default."""

    company = models.ForeignKey(Company, on_delete=models.CASCADE, related_name="app_configs")
    app = models.ForeignKey(AppModule, on_delete=models.CASCADE, related_name="company_configs")
    is_enabled = models.BooleanField("Đang dùng", default=True)
    order = models.IntegerField("Thứ tự", null=True, blank=True)
    label = models.CharField("Tên hiển thị riêng", max_length=100, blank=True)
    group = models.CharField("Nhóm riêng", max_length=60, blank=True)

    class Meta:
        ordering = ("order",)
        constraints = [models.UniqueConstraint(fields=("company", "app"), name="uniq_company_app")]
        verbose_name = "App của công ty"
        verbose_name_plural = "App của công ty"
