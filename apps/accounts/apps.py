from django.apps import AppConfig


class AccountsConfig(AppConfig):
    name = "apps.accounts"
    label = "accounts"
    verbose_name = "Tài khoản"

    def ready(self):
        from . import signals  # noqa: F401
