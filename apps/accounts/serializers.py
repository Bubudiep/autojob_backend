from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers

from apps.companies.serializers import MyCompanySerializer
from apps.workforce.models import Worker

from .models import Profile, User


class ProfileSerializer(serializers.ModelSerializer):
    # Ảnh đại diện chỉ đổi qua /api/me/avatar/ (không cho gán id file bất kỳ, kể cả file công ty khác)
    avatar = serializers.PrimaryKeyRelatedField(read_only=True)

    class Meta:
        model = Profile
        exclude = ("id", "user", "created_at", "updated_at")


class MeSerializer(serializers.ModelSerializer):
    company = MyCompanySerializer(read_only=True)
    profile = ProfileSerializer(read_only=True)
    worker_id = serializers.SerializerMethodField()
    is_platform_admin = serializers.BooleanField(read_only=True)

    class Meta:
        model = User
        fields = (
            "id", "username", "login_id", "full_name", "email", "phone", "role", "must_change_password",
            "is_platform_admin", "is_superuser", "company", "profile", "worker_id", "last_login",
        )
        read_only_fields = ("is_superuser",)

    def get_worker_id(self, user):
        if not user.company_id:
            return None
        return Worker.objects.filter(company_id=user.company_id, user=user).values_list("id", flat=True).first()


class MeUpdateSerializer(serializers.ModelSerializer):
    profile = ProfileSerializer(required=False)

    class Meta:
        model = User
        fields = ("full_name", "email", "phone", "profile")

    def update(self, instance, validated_data):
        profile = validated_data.pop("profile", None)
        for k, v in validated_data.items():
            setattr(instance, k, v)
        instance.save()
        if profile:
            Profile.objects.update_or_create(user=instance, defaults=profile)
        return instance


class ChangePasswordSerializer(serializers.Serializer):
    old_password = serializers.CharField(required=False, allow_blank=True)
    new_password = serializers.CharField()

    def validate(self, attrs):
        user = self.context["request"].user
        # Lần đầu bị bắt đổi mật khẩu thì không cần mật khẩu cũ
        if not user.must_change_password and not user.check_password(attrs.get("old_password") or ""):
            raise serializers.ValidationError({"old_password": "Mật khẩu hiện tại không đúng."})
        validate_password(attrs["new_password"], user)
        return attrs
