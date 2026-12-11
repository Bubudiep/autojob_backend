from django.db import migrations


def seed(apps, schema_editor):
    from apps.modules.catalog import DEFAULT_APPS

    AppModule = apps.get_model("modules", "AppModule")
    for i, (key, name, group, icon, roles, core, desc) in enumerate(DEFAULT_APPS):
        AppModule.objects.get_or_create(key=key, defaults={
            "name": name, "group": group, "icon": icon, "roles": roles, "is_core": core,
            "description": desc, "order": i * 10,
        })


class Migration(migrations.Migration):
    dependencies = [("modules", "0001_initial")]
    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
