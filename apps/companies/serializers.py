from django.urls import reverse
from rest_framework import serializers

from apps.core.uploads import prepare_upload

from .models import Company, CompanyFile


def branding_url(request, company: Company, kind: str) -> str | None:
    if not getattr(company, kind):
        return None
    url = reverse("public-company-branding", kwargs={"code": company.code, "kind": kind})
    # thêm updated_at để trình duyệt không giữ cache ảnh cũ
    url = f"{url}?v={int(company.updated_at.timestamp())}"
    return request.build_absolute_uri(url) if request else url


class PublicCompanySerializer(serializers.ModelSerializer):
    logo_url = serializers.SerializerMethodField()
    avatar_url = serializers.SerializerMethodField()
    background_url = serializers.SerializerMethodField()
    slogan = serializers.SerializerMethodField()
    about = serializers.SerializerMethodField()

    class Meta:
        model = Company
        fields = ("code", "name", "short_name", "primary_color", "logo_url", "avatar_url", "background_url",
                  "slogan", "about")

    def get_slogan(self, obj):
        settings = getattr(obj, "settings", None)
        return settings.slogan if settings else ""

    def get_about(self, obj):
        """Giới thiệu: công ty tự ghi trong Cài đặt, trống thì lấy mô tả do quản trị nền tảng nhập."""
        settings = getattr(obj, "settings", None)
        return (settings.about if settings else "").strip() or obj.description.strip()

    def get_logo_url(self, obj):
        return branding_url(self.context.get("request"), obj, "logo")

    def get_avatar_url(self, obj):
        return branding_url(self.context.get("request"), obj, "avatar")

    def get_background_url(self, obj):
        return branding_url(self.context.get("request"), obj, "background")


class MyCompanySerializer(PublicCompanySerializer):
    """Công ty của user đang đăng nhập — có api_key để gửi header X-Company-Key."""

    plan_name = serializers.CharField(source="plan.name", default=None)
    plan_expired = serializers.BooleanField(read_only=True)

    class Meta(PublicCompanySerializer.Meta):
        fields = (*PublicCompanySerializer.Meta.fields, "api_key", "plan_name", "plan_expires_at", "plan_expired")


class CompanyFileSerializer(serializers.ModelSerializer):
    uploaded_by = serializers.StringRelatedField()

    class Meta:
        model = CompanyFile
        fields = (
            "id",
            "category",
            "file",
            "original_name",
            "size",
            "content_type",
            "uploaded_by",
            "created_at",
        )
        read_only_fields = ("id", "original_name", "size", "content_type", "uploaded_by", "created_at")
        extra_kwargs = {"file": {"write_only": True}}

    def validate_file(self, f):
        """Chặn đuôi nguy hiểm, giới hạn dung lượng, nén ảnh (apps/core/uploads.py)."""
        return prepare_upload(f, field=None)

    def create(self, validated_data):
        f = validated_data["file"]
        validated_data.setdefault("original_name", f.name[:255])
        validated_data.setdefault("size", f.size)
        validated_data.setdefault("content_type", getattr(f, "content_type", "") or "")
        return super().create(validated_data)
