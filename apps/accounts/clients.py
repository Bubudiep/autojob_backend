"""Tách biệt hai app: frontend/ (công ty) và admin/ (quản trị nền tảng).

Mỗi app có OAuth client riêng. Token cấp cho client nào chỉ dùng được cho phía đó, và
mỗi phía chỉ nhận đúng loại tài khoản của mình:

- COMPANY  (frontend/): user thuộc một công ty.
- PLATFORM (admin/):    quản trị nền tảng (không thuộc công ty, is_staff / is_superuser).
"""

from django.conf import settings
from oauth2_provider.models import AccessToken

COMPANY = "company"
PLATFORM = "platform"


def client_kind(client_id: str | None) -> str | None:
    if client_id == settings.FRONTEND_OAUTH_CLIENT_ID:
        return COMPANY
    if client_id == settings.ADMIN_OAUTH_CLIENT_ID:
        return PLATFORM
    return None


def token_kind(token) -> str | None:
    """Loại client của access token. None = không phải token OAuth (vd. đăng nhập session ở Django admin)."""
    if isinstance(token, AccessToken):
        return client_kind(token.application.client_id if token.application_id else None)
    return None


def user_fits(user, kind: str | None) -> bool:
    if not user or not user.is_authenticated or not user.is_active:
        return False
    if kind == COMPANY:
        return user.company_id is not None
    if kind == PLATFORM:
        return user.is_platform_admin
    return False


def request_kind_ok(request, kind: str) -> bool:
    """Request đi bằng token của đúng app (hoặc bằng session — chỉ dùng cho dev / Django admin)."""
    auth = getattr(request, "auth", None)
    if isinstance(auth, AccessToken):
        return token_kind(auth) == kind
    return True


def access_grant(token):
    """Lượt "vào công ty ở chế độ quản trị" gắn với access token (None nếu là token đăng nhập thường)."""
    if not isinstance(token, AccessToken) or token_kind(token) != COMPANY:
        return None
    from .models import CompanyAccessGrant

    return CompanyAccessGrant.objects.select_related("company__plan").filter(access_token=token).first()
