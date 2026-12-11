from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from django.contrib.auth.forms import AdminUserCreationForm, UserChangeForm

from .models import CompanyAccessGrant, Profile, User


class ProfileInline(admin.StackedInline):
    model = Profile
    can_delete = False
    raw_id_fields = ("avatar",)


class UserCreateForm(AdminUserCreationForm):
    class Meta:
        model = User
        fields = ("company", "username", "role")

    def clean_username(self):
        # Form gốc kiểm tra trùng username toàn hệ thống; ở đây chỉ cần duy nhất trong công ty
        # (đã có UniqueConstraint company+username kiểm tra khi validate model).
        return self.cleaned_data.get("username", "").strip().lower()


class UserEditForm(UserChangeForm):
    class Meta:
        model = User
        fields = "__all__"


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    form = UserEditForm
    add_form = UserCreateForm
    inlines = [ProfileInline]
    ordering = ("company", "username")
    list_display = ("login_id", "full_name", "company", "role", "is_active", "last_login")
    list_filter = ("company", "role", "is_active", "is_staff", "is_superuser")
    search_fields = ("login_id", "username", "full_name", "phone", "email")
    readonly_fields = ("login_id", "last_login", "date_joined")
    fieldsets = (
        (None, {"fields": ("company", "username", "login_id", "password")}),
        ("Thông tin", {"fields": ("full_name", "email", "phone", "role", "must_change_password")}),
        ("Quyền", {"fields": ("is_active", "is_staff", "is_superuser", "groups", "user_permissions")}),
        ("Thời gian", {"fields": ("last_login", "date_joined")}),
    )
    add_fieldsets = ((None, {"classes": ("wide",), "fields": ("company", "username", "role", "password1", "password2")}),)


@admin.register(CompanyAccessGrant)
class CompanyAccessGrantAdmin(admin.ModelAdmin):
    """Nhật ký quản trị nền tảng vào app công ty (chỉ xem)."""

    list_display = ("created_at", "admin", "company", "exchanged_at", "ip_address")
    list_filter = ("company",)
    readonly_fields = [f.name for f in CompanyAccessGrant._meta.fields if f.name != "code"]
    exclude = ("code",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
