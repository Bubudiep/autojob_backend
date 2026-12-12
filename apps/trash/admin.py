from django.contrib import admin

from .models import DeletedRecord


@admin.register(DeletedRecord)
class DeletedRecordAdmin(admin.ModelAdmin):
    list_display = ("collection", "object_pk", "title", "company", "deleted_by", "created_at", "restored_at")
    list_filter = ("company", "collection")
    search_fields = ("title", "object_pk")
    readonly_fields = [f.name for f in DeletedRecord._meta.fields]
