"""API mục "Đã xoá" — chỉ owner / admin công ty (staff, NLĐ không xem được)."""

from django.db import transaction
from rest_framework import mixins, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.filters import OrderingFilter, SearchFilter
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from apps.api.views import Pagination
from apps.audit.models import StaffActionLog
from apps.companies.tenancy import HasCompanyAccess, is_company_admin
from apps.modules.access import RESOURCE_APPS, AppEnabled

from .models import DeletedRecord
from .services import purge, restore


class DeletedRecordSerializer(serializers.ModelSerializer):
    deleted_by_label = serializers.SerializerMethodField()
    restored_by_label = serializers.SerializerMethodField()

    class Meta:
        model = DeletedRecord
        fields = ("id", "collection", "model_label", "object_pk", "title", "related_count", "deleted_by",
                  "deleted_by_label", "deleted_by_role", "restored_at", "restored_by", "restored_by_label",
                  "files", "created_at")

    @staticmethod
    def _label(user):
        return (user.full_name or user.username) if user else None

    def get_deleted_by_label(self, obj):
        return self._label(obj.deleted_by)

    def get_restored_by_label(self, obj):
        return self._label(obj.restored_by)


class DeletedRecordDetailSerializer(DeletedRecordSerializer):
    class Meta(DeletedRecordSerializer.Meta):
        fields = (*DeletedRecordSerializer.Meta.fields, "snapshot", "nulled")


class IsCompanyAdmin(HasCompanyAccess):
    message = "Chỉ quản trị công ty mới xem được mục Đã xoá."

    def has_permission(self, request, view):
        return super().has_permission(request, view) and is_company_admin(request)


class DeletedRecordViewSet(mixins.ListModelMixin, mixins.RetrieveModelMixin, mixins.DestroyModelMixin,
                           viewsets.GenericViewSet):
    """GET /api/trash/ (?collection=&restored=0|1&search=) · GET /api/trash/<id>/ (kèm dữ liệu đã chụp)
    POST /api/trash/<id>/restore/ · DELETE /api/trash/<id>/ = xoá vĩnh viễn."""

    permission_classes = [IsAuthenticated, IsCompanyAdmin, AppEnabled]
    required_apps = RESOURCE_APPS["trash"]
    pagination_class = Pagination
    filter_backends = [SearchFilter, OrderingFilter]
    search_fields = ["title", "object_pk", "collection"]
    ordering_fields = ["created_at", "collection", "restored_at"]

    def get_queryset(self):
        qs = DeletedRecord.objects.filter(company=self.request.company).select_related("deleted_by", "restored_by")
        params = self.request.query_params
        if params.get("collection"):
            qs = qs.filter(collection=params["collection"])
        if params.get("restored") in ("0", "1"):
            qs = qs.filter(restored_at__isnull=params["restored"] == "0")
        if params.get("deleted_by"):
            qs = qs.filter(deleted_by=params["deleted_by"])
        return qs

    def get_serializer_class(self):
        return DeletedRecordDetailSerializer if self.action == "retrieve" else DeletedRecordSerializer

    def _log(self, obj, action_, note):
        StaffActionLog.objects.create(
            company=self.request.company, actor=self.request.user, actor_role_snapshot=self.request.role,
            target_collection=obj.collection, target_record=obj.object_pk, action=action_, note=note,
            after={"trash_id": obj.id, "title": obj.title, "related_count": obj.related_count},
        )

    @action(detail=True, methods=["post"])
    def restore(self, request, pk=None):
        obj = self.get_object()
        with transaction.atomic():
            restore(request, obj)
            self._log(obj, StaffActionLog.Action.RESTORE, "Khôi phục từ mục Đã xoá")
        return Response(DeletedRecordSerializer(obj).data)

    def perform_destroy(self, instance):
        if self.request.role != "owner" and self.request.role != "admin":
            raise PermissionDenied()
        with transaction.atomic():
            self._log(instance, StaffActionLog.Action.PURGE, "Xoá vĩnh viễn khỏi mục Đã xoá")
            purge(instance)
