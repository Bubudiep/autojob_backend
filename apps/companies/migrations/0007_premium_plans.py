"""Gói Cao cấp (giao diện Liquid Glass) và Siêu cấp (thêm app máy tính riêng).

Tạo ở trạng thái ngừng bán, giá 0: quản trị nền tảng đặt giá, hạn mức rồi bật bán trong trang Gói dịch vụ.
"""

from django.db import migrations

PLANS = (
    ("premium", "Cao cấp", ["liquid_glass"], 4),
    ("ultimate", "Siêu cấp", ["liquid_glass", "desktop_client"], 5),
)


def create(apps, schema_editor):
    Plan = apps.get_model("companies", "Plan")
    for code, name, features, order in PLANS:
        Plan.objects.get_or_create(code=code, defaults={
            "name": name, "features": features, "order": order, "is_active": False, "price_per_month": 0,
        })


def remove(apps, schema_editor):
    Plan = apps.get_model("companies", "Plan")
    Plan.objects.filter(code__in=[p[0] for p in PLANS], companies__isnull=True).delete()


class Migration(migrations.Migration):
    dependencies = [("companies", "0006_settings_staff_visibility")]
    operations = [migrations.RunPython(create, remove)]
