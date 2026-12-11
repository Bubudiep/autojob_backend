from django.contrib import admin

from .models import Company, CompanyFile, CompanySettings, Plan, UidCounter


@admin.register(Plan)
class PlanAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "max_users", "max_storage_mb", "price_per_month", "is_active")


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = ("code", "name", "plan", "plan_expires_at", "is_active", "created_at")
    search_fields = ("code", "name", "tax_code")
    list_filter = ("is_active", "plan")
    readonly_fields = ("api_key",)

    def get_readonly_fields(self, request, obj=None):
        # code = tên thư mục files/<code> + tiền tố đăng nhập → khoá sau khi tạo
        return ("code", "api_key") if obj else ("api_key",)


@admin.register(CompanySettings)
class CompanySettingsAdmin(admin.ModelAdmin):
    list_display = ("company", "display_name", "hotline")


@admin.register(UidCounter)
class UidCounterAdmin(admin.ModelAdmin):
    list_display = ("company", "counter_key", "counter_type", "current_value")
    list_filter = ("company",)


@admin.register(CompanyFile)
class CompanyFileAdmin(admin.ModelAdmin):
    list_display = ("original_name", "company", "category", "size", "uploaded_by", "created_at")
    list_filter = ("company", "category")
    search_fields = ("original_name",)
