import environ
from django.conf import settings
from django.core.management.base import BaseCommand
from oauth2_provider.models import Application

from apps.companies.models import Plan

DEFAULT_PLANS = [
    {"code": "trial", "name": "Dùng thử", "max_users": 20, "max_storage_mb": 500, "price_per_month": 0, "order": 0},
    {"code": "basic", "name": "Cơ bản", "max_users": 200, "max_storage_mb": 5_000, "price_per_month": 990_000, "order": 1},
    {"code": "pro", "name": "Chuyên nghiệp", "max_users": 1_000, "max_storage_mb": 30_000, "price_per_month": 2_990_000, "order": 2},
    {"code": "enterprise", "name": "Doanh nghiệp", "max_users": None, "max_storage_mb": None, "price_per_month": 0, "order": 3},
]


class Command(BaseCommand):
    help = "Tạo OAuth2 client (public + PKCE) cho frontend/ và admin/, cùng các gói dịch vụ mặc định."

    def handle(self, *args, **options):
        env = environ.Env()
        clients = [
            ("AutoJob Frontend", settings.FRONTEND_OAUTH_CLIENT_ID,
             env.list("FRONTEND_REDIRECT_URIS", default=[f"{settings.FRONTEND_URL}/auth/callback",
                                                         f"{settings.NEW_FRONTEND_URL}/auth/callback"])),
            ("AutoJob Admin", settings.ADMIN_OAUTH_CLIENT_ID,
             env.list("ADMIN_REDIRECT_URIS", default=[f"{settings.ADMIN_URL}/auth/callback"])),
        ]
        for name, client_id, uris in clients:
            app, created = Application.objects.update_or_create(
                client_id=client_id,
                defaults={
                    "name": name,
                    "client_type": Application.CLIENT_PUBLIC,
                    "authorization_grant_type": Application.GRANT_AUTHORIZATION_CODE,
                    "redirect_uris": " ".join(uris),
                    "skip_authorization": True,
                },
            )
            self.stdout.write(f"OAuth client '{client_id}' {'đã tạo' if created else 'đã cập nhật'} → {' '.join(uris)}")

        for plan in DEFAULT_PLANS:
            _, created = Plan.objects.get_or_create(code=plan["code"], defaults=plan)
            if created:
                self.stdout.write(f"Gói '{plan['name']}' đã tạo")
        from apps.modules.catalog import DEFAULT_APPS
        from apps.modules.models import AppModule

        for i, (key, name, group, icon, roles, core, desc) in enumerate(DEFAULT_APPS):
            _, created = AppModule.objects.get_or_create(key=key, defaults={
                "name": name, "group": group, "icon": icon, "roles": roles, "is_core": core,
                "description": desc, "order": i * 10,
            })
            if created:
                self.stdout.write(f"App '{name}' đã tạo")
        self.stdout.write(self.style.SUCCESS("Xong."))
