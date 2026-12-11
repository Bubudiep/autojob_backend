from django.urls import path

from .views import BackupExportView, BackupRestoreView

urlpatterns = [
    path("backup/export/", BackupExportView.as_view(), name="backup-export"),
    path("backup/restore/", BackupRestoreView.as_view(), name="backup-restore"),
]
