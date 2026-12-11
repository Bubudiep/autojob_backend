from rest_framework import serializers

from apps.accounts.models import User

from .models import AppModule

ROLES = set(User.Role.values)


class AppModuleSerializer(serializers.ModelSerializer):
    companies_count = serializers.SerializerMethodField()

    class Meta:
        model = AppModule
        fields = ("id", "key", "name", "description", "icon", "group", "roles", "order",
                  "is_core", "is_default", "is_active", "companies_count", "created_at", "updated_at")
        read_only_fields = ("id", "created_at", "updated_at")

    def get_companies_count(self, obj):
        """Số công ty đang dùng app (có cấu hình bật, hoặc chưa cấu hình mà app bật sẵn)."""
        usage = self.context.get("usage") or {}
        return usage.get(obj.id, 0)

    def validate_key(self, value):
        if self.instance and self.instance.key != value:
            raise serializers.ValidationError("Không đổi được mã app sau khi tạo.")
        return value

    def validate_roles(self, value):
        if not isinstance(value, list) or any(r not in ROLES for r in value):
            raise serializers.ValidationError(f"Danh sách vai trò trong: {', '.join(sorted(ROLES))}.")
        return list(dict.fromkeys(value))


class CompanyAppItemSerializer(serializers.Serializer):
    """Một dòng khi lưu danh sách app của công ty."""

    app = serializers.PrimaryKeyRelatedField(queryset=AppModule.objects.all())
    enabled = serializers.BooleanField()
    order = serializers.IntegerField(required=False, allow_null=True)
    label = serializers.CharField(required=False, allow_blank=True, max_length=100, default="")
    group = serializers.CharField(required=False, allow_blank=True, max_length=60, default="")


def company_row_data(row):
    app = row["app"]
    return {
        "app": app.id,
        "key": app.key,
        "name": app.name,
        "description": app.description,
        "icon": app.icon,
        "default_group": app.group,
        "roles": app.roles,
        "is_core": app.is_core,
        "is_default": app.is_default,
        "configured": row["configured"],
        "enabled": row["enabled"],
        "order": row["order"],
        "label": row["label"],
        "group": row["group"],
    }
