from django.urls import path

from apps.ops.terminal import TerminalConsumer

from .consumers import CompanyConsumer

websocket_urlpatterns = [
    path("ws/realtime/", CompanyConsumer.as_asgi()),
    path("ws/ops/terminal/", TerminalConsumer.as_asgi()),
]
