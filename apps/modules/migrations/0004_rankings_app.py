from django.db import migrations


def add_new_apps(apps, schema_editor):
    """Thêm app mới trong danh mục (app cũ giữ nguyên cấu hình)."""
    from apps.modules.catalog import DEFAULT_APPS

    AppModule = apps.get_model("modules", "AppModule")
    for i, (key, name, group, icon, roles, core, desc) in enumerate(DEFAULT_APPS):
        AppModule.objects.get_or_create(key=key, defaults={
            "name": name, "group": group, "icon": icon, "roles": roles, "is_core": core,
            "description": desc, "order": i * 10,
        })


class Migration(migrations.Migration):
    dependencies = [("modules", "0003_members_admin_only")]
    operations = [migrations.RunPython(add_new_apps, migrations.RunPython.noop)]