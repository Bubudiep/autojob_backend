"""Văn phòng admin: sổ tay, tiến độ công việc.
PocketBase: notebook_categories, notebook_entries, work_progress_tabs/statuses/tasks.
"""

from django.conf import settings
from django.db import models

from apps.companies.models import TenantModel
from apps.core.fields import money
from apps.workforce.models import Worker

User = settings.AUTH_USER_MODEL


class NotebookCategory(TenantModel):
    name = models.CharField(max_length=255)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")

    class Meta(TenantModel.Meta):
        ordering = ("name",)


class NotebookEntry(TenantModel):
    date = models.DateField(null=True, blank=True)
    category = models.ForeignKey(NotebookCategory, on_delete=models.SET_NULL, null=True, blank=True, related_name="entries")
    worker = models.ForeignKey(Worker, on_delete=models.SET_NULL, null=True, blank=True, related_name="+")
    other_person = models.CharField(max_length=255, blank=True)
    amount = money()
    note = models.TextField(blank=True)
    status = models.CharField(
        max_length=20,
        choices=[("pending", "Chờ"), ("done", "Xong"), ("cancelled", "Huỷ"), ("other", "Khác")],
        default="pending",
    )
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")

    class Meta(TenantModel.Meta):
        ordering = ("-date", "-created_at")


class WorkProgressTab(TenantModel):
    name = models.CharField(max_length=255)
    position = models.IntegerField(default=0)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")

    class Meta(TenantModel.Meta):
        ordering = ("position",)


class WorkProgressStatus(TenantModel):
    tab = models.ForeignKey(WorkProgressTab, on_delete=models.CASCADE, related_name="statuses")
    name = models.CharField(max_length=255)
    position = models.IntegerField(default=0)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")

    class Meta(TenantModel.Meta):
        ordering = ("tab", "position")


class WorkProgressTask(TenantModel):
    tab = models.ForeignKey(WorkProgressTab, on_delete=models.CASCADE, related_name="tasks")
    status = models.ForeignKey(WorkProgressStatus, on_delete=models.PROTECT, related_name="tasks")
    name = models.CharField(max_length=500)
    position = models.IntegerField(default=0)
    created_by = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, related_name="+")

    class Meta(TenantModel.Meta):
        ordering = ("tab", "position")
