"""Xác thực WebSocket bằng OAuth2 access token: ws://.../ws/...?token=<access_token>

Trình duyệt không gửi được header Authorization khi mở WebSocket nên token đi qua query string.
Nếu không có token, giữ user từ session (AuthMiddlewareStack) — tiện cho admin/dev.
"""

from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from django.contrib.auth.models import AnonymousUser
from channels.middleware import BaseMiddleware
from oauth2_provider.models import AccessToken

from apps.accounts.clients import COMPANY, client_kind


@database_sync_to_async
def _access_from_token(token: str):
    access = AccessToken.objects.select_related("user", "application").filter(token=token).first()
    if access is None or not access.is_valid():
        return None
    # realtime chỉ dành cho app công ty: token của app quản trị không mở được socket
    if client_kind(access.application.client_id if access.application_id else None) != COMPANY:
        return None
    return access


class OAuth2TokenAuthMiddleware(BaseMiddleware):
    async def __call__(self, scope, receive, send):
        query = parse_qs(scope.get("query_string", b"").decode())
        token = (query.get("token") or [""])[0]
        if token:
            # có token thì chỉ tin token — không rơi về user của session
            access = await _access_from_token(token)
            scope["user"] = access.user if access is not None else AnonymousUser()
            scope["access_token"] = access
        return await super().__call__(scope, receive, send)
