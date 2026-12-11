from django.db import migrations

STAFF = ["owner", "admin", "staff"]
ADMIN = ["owner", "admin"]


def forwards(apps, schema_editor):
    # Mục "Tài khoản" (nhóm Hệ thống) chỉ cho quản trị công ty. Chỉ đổi nếu vẫn là giá trị mặc định cũ
    # (không ghi đè cấu hình nền tảng đã sửa tay ở admin).
    AppModule = apps.get_model("modules", "AppModule")
    for app in AppModule.objects.filter(key="members"):
        if sorted(app.roles or []) == sorted(STAFF):
            app.roles = ADMIN
            app.save(update_fields=["roles"])


def backwards(apps, schema_editor):
    AppModule = apps.get_model("modules", "AppModule")
    for app in AppModule.objects.filter(key="members"):
        if sorted(app.roles or []) == sorted(ADMIN):
            app.roles = STAFF
            app.save(update_fields=["roles"])


class Migration(migrations.Migration):
    dependencies = [("modules", "0002_seed_default_apps")]
    operations = [migrations.RunPython(forwards, backwards)]
