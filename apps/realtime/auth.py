"""Xác thực WebSocket bằng OAuth2 access token của app công ty.

Trình duyệt không gửi được header Authorization khi mở WebSocket. Token đi qua header
`Sec-WebSocket-Protocol` (không nằm trên URL → không lọt vào log truy cập của Nginx / proxy):

    new WebSocket(url, ["autojob.v1", "bearer." + accessToken])

Server chỉ chọn lại "autojob.v1" (không bao giờ trả token về). Không có token → không mở được socket
(không dùng phiên đăng nhập / cookie, tránh mở socket bằng cookie từ trang khác).
"""

from channels.db import database_sync_to_async
from channels.middleware import BaseMiddleware
from django.contrib.auth.models import AnonymousUser
from oauth2_provider.models import AccessToken

from apps.accounts.clients import COMPANY, client_kind

SUBPROTOCOL = "autojob.v1"
TOKEN_PREFIX = "bearer."


def token_from_scope(scope) -> str:
    for proto in scope.get("subprotocols") or []:
        if proto.startswith(TOKEN_PREFIX):
            return proto[len(TOKEN_PREFIX):]
    return ""


@database_sync_to_async
def load_access(token: str | None = None, pk: int | None = None):
    """AccessToken còn hiệu lực của app công ty, kèm user; None nếu không hợp lệ."""
    qs = AccessToken.objects.select_related("user", "application")
    access = qs.filter(pk=pk).first() if pk is not None else qs.filter(token=token).first()
    if access is None or not access.is_valid() or not access.user.is_active:
        return None
    # realtime chỉ dành cho app công ty: token của app quản trị không mở được socket
    if client_kind(access.application.client_id if access.application_id else None) != COMPANY:
        return None
    return access


class OAuth2TokenAuthMiddleware(BaseMiddleware):
    async def __call__(self, scope, receive, send):
        token = token_from_scope(scope)
        access = await load_access(token=token) if token else None
        scope["user"] = access.user if access is not None else AnonymousUser()
        scope["access_token"] = access
        return await super().__call__(scope, receive, send)
