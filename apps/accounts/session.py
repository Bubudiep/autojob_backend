"""Hai app dùng hai cookie phiên khác nhau trên backend.

- App công ty (frontend/): cookie mặc định `SESSION_COOKIE_NAME`.
- App quản trị nền tảng (admin/) + Django admin: cookie `PLATFORM_SESSION_COOKIE_NAME`.

Nhờ vậy có thể đăng nhập cả hai cùng lúc trên một trình duyệt mà không đè / đăng xuất phiên của nhau.
"""

import time

from django.conf import settings
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.exceptions import SessionInterrupted
from django.contrib.sessions.middleware import SessionMiddleware
from django.utils.cache import patch_vary_headers
from django.utils.http import http_date

PLATFORM_PATHS = ("/accounts/admin-login/", "/admin/")


def session_cookie_name(request) -> str:
    path = request.path
    is_platform = path.startswith(PLATFORM_PATHS) or (
        path.startswith("/o/authorize/") and request.GET.get("client_id") == settings.ADMIN_OAUTH_CLIENT_ID
    )
    return settings.PLATFORM_SESSION_COOKIE_NAME if is_platform else settings.SESSION_COOKIE_NAME


class SplitSessionMiddleware(SessionMiddleware):
    """Giống SessionMiddleware của Django, chỉ khác tên cookie chọn theo app."""

    def process_request(self, request):
        request.session_cookie_name = name = session_cookie_name(request)
        request.session = self.SessionStore(request.COOKIES.get(name))

    def process_response(self, request, response):
        name = getattr(request, "session_cookie_name", settings.SESSION_COOKIE_NAME)
        try:
            accessed = request.session.accessed
            modified = request.session.modified
            empty = request.session.is_empty()
        except AttributeError:
            return response
        if name in request.COOKIES and empty:
            response.delete_cookie(
                name,
                path=settings.SESSION_COOKIE_PATH,
                domain=settings.SESSION_COOKIE_DOMAIN,
                samesite=settings.SESSION_COOKIE_SAMESITE,
            )
            need_vary_cookie = True
        else:
            need_vary_cookie = accessed
            if (modified or settings.SESSION_SAVE_EVERY_REQUEST) and not empty:
                if request.session.get_expire_at_browser_close():
                    max_age = expires = None
                else:
                    max_age = request.session.get_expiry_age()
                    expires = http_date(time.time() + max_age)
                if response.status_code < 500:
                    try:
                        request.session.save()
                    except UpdateError:
                        raise SessionInterrupted("Phiên đã bị xoá trước khi request hoàn tất.")
                    response.set_cookie(
                        name,
                        request.session.session_key,
                        max_age=max_age,
                        expires=expires,
                        domain=settings.SESSION_COOKIE_DOMAIN,
                        path=settings.SESSION_COOKIE_PATH,
                        secure=settings.SESSION_COOKIE_SECURE or None,
                        httponly=settings.SESSION_COOKIE_HTTPONLY or None,
                        samesite=settings.SESSION_COOKIE_SAMESITE,
                    )
                    need_vary_cookie = True
        if need_vary_cookie:
            patch_vary_headers(response, ("Cookie",))
        return response
