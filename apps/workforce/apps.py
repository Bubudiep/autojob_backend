from django.apps import AppConfig


class WorkforceConfig(AppConfig):
    name = "apps.workforce"
    label = "workforce"

    def ready(self):
        from .scope import connect_scope_signals

        connect_scope_signals()
