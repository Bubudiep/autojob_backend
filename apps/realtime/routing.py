from django.urls import path

from .consumers import CompanyConsumer

websocket_urlpatterns = [
    path("ws/realtime/", CompanyConsumer.as_asgi()),
]
