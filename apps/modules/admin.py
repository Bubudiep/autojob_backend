from django.contrib import admin

from .models import AppModule, CompanyApp


@admin.register(AppModule)
class AppModuleAdmin(admin.ModelAdmin):
    list_display = ("key", "name", "group", "order", "is_core", "is_default", "is_active")
    search_fields = ("key", "name")


@admin.register(CompanyApp)
class CompanyAppAdmin(admin.ModelAdmin):
    list_display = ("company", "app", "is_enabled", "order", "label", "group")
    list_filter = ("app",)
