from django.contrib.auth import get_user_model
from rest_framework import serializers
from rest_framework.relations import ManyRelatedField, RelatedField

from .resources import Resource

User = get_user_model()


def label_of(obj) -> str | None:
    if obj is None:
        return None
    return getattr(obj, "display_name", None) or str(obj)


class TenantScopedSerializer(serializers.ModelSerializer):
    """Giới hạn mọi field quan hệ về đúng công ty hiện tại → không gán chéo dữ liệu công ty khác."""

    def get_fields(self):
        fields = super().get_fields()
        request = self.context.get("request")
        company = getattr(request, "company", None)
        if company is None:
            return fields
        for f in fields.values():
            rel = f.child_relation if isinstance(f, ManyRelatedField) else f
            if not isinstance(rel, RelatedField) or rel.queryset is None:
                continue
            model = rel.queryset.model
            if model is User:
                rel.queryset = rel.queryset.filter(company=company)
            elif any(fld.name == "company" for fld in model._meta.fields):
                rel.queryset = rel.queryset.filter(company=company)
        return fields


def _label_getter(field_name: str):
    def getter(self, obj):
        return label_of(getattr(obj, field_name))

    return getter


def build_serializer(resource: Resource) -> type[serializers.ModelSerializer]:
    model = resource.model
    fk_names = [f.name for f in model._meta.fields if f.many_to_one and f.name != "company"]

    field_names = {f.name for f in model._meta.fields}
    # Field server tự gán (người tạo, hồ sơ NLĐ của chính worker) → client không bắt buộc gửi
    server_filled = set(resource.creator_fields)
    if resource.worker_path == "worker__user":
        server_filled.add("worker")
    elif resource.worker_path == "user":
        server_filled.add("user")
    extra_kwargs = {
        name: {"required": False}
        for name in server_filled & field_names
        if name not in resource.read_only_fields
    }
    meta_attrs = {
        "model": model,
        "exclude": ("company",),
        "read_only_fields": ("legacy_id", "created_at", "updated_at", *resource.read_only_fields),
        "extra_kwargs": extra_kwargs,
    }
    if resource.key == "employment-histories":
        # "1 lần Đang làm / NLĐ" kiểm tra sau khi server suy ra trạng thái từ ngày nghỉ (history_rules)
        meta_attrs["validators"] = []
    meta = type("Meta", (), meta_attrs)
    attrs: dict = {"Meta": meta}
    for name in fk_names:
        attrs[f"{name}_label"] = serializers.SerializerMethodField()
        attrs[f"get_{name}_label"] = _label_getter(name)
    return type(f"{model.__name__}Serializer", (TenantScopedSerializer,), attrs)
