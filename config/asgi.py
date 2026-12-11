import os

from django.core.asgi import get_asgi_application

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

# Khởi tạo Django trước khi import code dùng ORM.
django_asgi_app = get_asgi_application()

from channels.routing import ProtocolTypeRouter, URLRouter  # noqa: E402
from channels.security.websocket import OriginValidator  # noqa: E402
from django.conf import settings  # noqa: E402

from apps.realtime.auth import OAuth2TokenAuthMiddleware  # noqa: E402
from apps.realtime.routing import websocket_urlpatterns  # noqa: E402

application = ProtocolTypeRouter(
    {
        "http": django_asgi_app,
        # WebSocket mở từ domain của app (aut / new / admin), khác domain API → kiểm Origin theo danh sách CORS,
        # không theo ALLOWED_HOSTS (chỉ chứa domain API).
        "websocket": OriginValidator(
            OAuth2TokenAuthMiddleware(URLRouter(websocket_urlpatterns)),  # chỉ token, không dùng session/cookie
            list(settings.CORS_ALLOWED_ORIGINS),
        ),
    }
)
