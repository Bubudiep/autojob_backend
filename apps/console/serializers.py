from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

from apps.accounts.models import Profile, User
from apps.companies.features import PLAN_FEATURES, company_features
from apps.companies.models import Company, Plan
from apps.companies.serializers import branding_url
from apps.companies.theme import effective_theme, validate_theme
from apps.core.uploads import prepare_upload


class PlanSerializer(serializers.ModelSerializer):
    """Tính năng hệ thống (PLAN_FEATURES) đọc / ghi qua ô tích feature_<mã>; các dòng tự do khác trong features giữ nguyên."""

    companies_count = serializers.IntegerField(read_only=True, default=0)

    class Meta:
        model = Plan
        fields = "__all__"

    def to_representation(self, instance):
        data = super().to_representation(instance)
        for code in PLAN_FEATURES:
            data[f"feature_{code}"] = code in (instance.features or [])
        return data

    def to_internal_value(self, data):
        flags = {code: data.get(f"feature_{code}") for code in PLAN_FEATURES if f"feature_{code}" in data}
        value = super().to_internal_value(data)
        if flags:
            current = value.get("features", self.instance.features if self.instance else []) or []
            features = [f for f in current if f not in flags]
            features += [code for code, on in flags.items() if on in (True, "true", "1", 1)]
            value["features"] = features
        return value


class CompanySerializer(serializers.ModelSerializer):
    plan_name = serializers.CharField(source="plan.name", read_only=True, default=None)
    users_count = serializers.IntegerField(read_only=True, default=0)
    storage_used_bytes = serializers.SerializerMethodField()
    max_users = serializers.IntegerField(read_only=True)
    max_storage_bytes = serializers.IntegerField(read_only=True)
    max_workers = serializers.IntegerField(read_only=True)
    max_factories = serializers.IntegerField(read_only=True)
    max_partners = serializers.IntegerField(read_only=True)
    workers_count = serializers.IntegerField(read_only=True, default=0)
    factories_count = serializers.IntegerField(read_only=True, default=0)
    partners_count = serializers.IntegerField(read_only=True, default=0)
    logo_url = serializers.SerializerMethodField()
    avatar_url = serializers.SerializerMethodField()
    background_url = serializers.SerializerMethodField()
    # upload: gửi multipart với field logo/avatar/background; gửi "" để xoá ảnh
    logo = serializers.ImageField(write_only=True, required=False, allow_null=True)
    avatar = serializers.ImageField(write_only=True, required=False, allow_null=True)
    background = serializers.ImageField(write_only=True, required=False, allow_null=True)
    effective_theme = serializers.SerializerMethodField()
    features = serializers.SerializerMethodField()

    class Meta:
        model = Company
        fields = (
            "id", "code", "api_key", "name", "short_name", "tax_code", "representative", "address", "phone",
            "email", "website", "description", "primary_color", "theme", "effective_theme", "features",
            "logo", "avatar", "background", "logo_url", "avatar_url", "background_url",
            "plan", "plan_name", "plan_started_at", "plan_expires_at",
            "max_users_override", "max_storage_mb_override", "max_users", "max_storage_bytes",
            "max_workers_override", "max_workers", "workers_count",
            "max_factories_override", "max_factories", "factories_count",
            "max_partners_override", "max_partners", "partners_count", "users_count", "storage_used_bytes", "is_active", "note", "created_at", "updated_at",
        )
        read_only_fields = ("id", "api_key", "created_at", "updated_at")

    def get_storage_used_bytes(self, obj):
        return obj.storage_used_bytes()

    def get_logo_url(self, obj):
        return branding_url(self.context.get("request"), obj, "logo")

    def get_avatar_url(self, obj):
        return branding_url(self.context.get("request"), obj, "avatar")

    def get_background_url(self, obj):
        return branding_url(self.context.get("request"), obj, "background")

    def get_effective_theme(self, obj):
        return effective_theme(obj)

    def get_features(self, obj):
        return company_features(obj)

    def validate_theme(self, value):
        return validate_theme(value)

    # logo / ảnh đại diện hiện nhỏ, ảnh nền phủ màn hình → nén theo cỡ hiển thị
    def validate_logo(self, value):
        return prepare_upload(value, strict_image=True, max_side=1024, field=None) if value else value

    def validate_avatar(self, value):
        return prepare_upload(value, strict_image=True, max_side=1024, field=None) if value else value

    def validate_background(self, value):
        return prepare_upload(value, strict_image=True, max_side=2560, field=None) if value else value

    def validate_code(self, value):
        if self.instance and self.instance.code != value:
            raise serializers.ValidationError("Không đổi được mã công ty sau khi tạo.")
        return value.lower()


class ProfileSerializer(serializers.ModelSerializer):
    class Meta:
        model = Profile
        exclude = ("id", "user", "avatar", "created_at", "updated_at")


class AccountSerializer(serializers.ModelSerializer):
    """Tài khoản nhân viên của 1 công ty (quản trị nền tảng tạo / sửa)."""

    company_code = serializers.CharField(source="company.code", read_only=True, default=None)
    company_name = serializers.CharField(source="company.name", read_only=True, default=None)
    password = serializers.CharField(write_only=True, required=False, allow_blank=False, style={"input_type": "password"})
    profile = ProfileSerializer(required=False)

    class Meta:
        model = User
        fields = (
            "id", "company", "company_code", "company_name", "username", "login_id", "role", "full_name",
            "email", "phone", "is_active", "must_change_password", "last_login", "date_joined",
            "password", "profile",
        )
        read_only_fields = ("id", "login_id", "last_login", "date_joined")

    def validate(self, attrs):
        company = attrs.get("company", getattr(self.instance, "company", None))
        if company is None:
            raise serializers.ValidationError({"company": "Tài khoản nhân viên phải thuộc một công ty."})
        username = attrs.get("username", getattr(self.instance, "username", "")).strip().lower()
        clash = User.objects.filter(company=company, username=username)
        if self.instance:
            clash = clash.exclude(pk=self.instance.pk)
        if clash.exists():
            raise serializers.ValidationError({"username": "Username đã tồn tại trong công ty này."})
        if self.instance is None:
            limit = company.max_users
            if limit is not None and User.objects.filter(company=company).count() >= limit:
                raise serializers.ValidationError({"company": f"Công ty đã đạt giới hạn {limit} tài khoản của gói."})
            if not attrs.get("password"):
                raise serializers.ValidationError({"password": "Cần mật khẩu khi tạo tài khoản."})
        if attrs.get("password"):
            validate_password(attrs["password"])
        return attrs

    def create(self, validated_data):
        profile = validated_data.pop("profile", None)
        password = validated_data.pop("password")
        user = User(**validated_data)
        user.set_password(password)
        user.save()
        if profile:
            Profile.objects.filter(user=user).update(**profile)
        return user

    def update(self, instance, validated_data):
        profile = validated_data.pop("profile", None)
        password = validated_data.pop("password", None)
        if "company" in validated_data and validated_data["company"] != instance.company:
            raise serializers.ValidationError({"company": "Không chuyển tài khoản sang công ty khác."})
        for k, v in validated_data.items():
            setattr(instance, k, v)
        if password:
            instance.set_password(password)
        instance.save()
        if profile:
            Profile.objects.update_or_create(user=instance, defaults=profile)
        return instance
