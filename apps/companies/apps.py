from django.apps import AppConfig


class CompaniesConfig(AppConfig):
    name = "apps.companies"
    label = "companies"
    verbose_name = "Công ty"

    def ready(self):
        from . import signals  # noqa: F401
