"""Chống dò mật khẩu: khoá tạm tài khoản sau nhiều lần nhập sai (dùng cho API đăng nhập và trang đăng nhập)."""

from django.conf import settings
from django.core.cache import cache
from rest_framework.exceptions import Throttled


class LoginFailureGuard:
    """Khoá tạm 1 tài khoản sau nhiều lần nhập SAI liên tiếp, bất kể từ IP nào (chặn dò mật khẩu phân tán).

    Chỉ đếm lần sai; đăng nhập đúng thì xoá bộ đếm. Bổ sung cho throttle theo IP (ScopedRateThrottle).
    Cấu hình: LOGIN_MAX_FAILURES (mặc định 10) lần trong LOGIN_FAILURE_WINDOW giây (mặc định 900).
    Lưu trong Django cache — production nhiều process cần cache dùng chung (Redis).
    """

    def __init__(self, kind: str, company: str, username: str):
        self.key = f"login-fail:{kind}:{company.strip().lower()}:{username.strip().lower()}"
        self.limit = getattr(settings, "LOGIN_MAX_FAILURES", 10)
        self.window = getattr(settings, "LOGIN_FAILURE_WINDOW", 900)

    def check(self):
        if cache.get(self.key, 0) >= self.limit:
            raise Throttled(detail="Tài khoản tạm khoá do nhập sai nhiều lần. Vui lòng thử lại sau ít phút.")

    def failed(self):
        if cache.add(self.key, 1, self.window):
            return
        try:
            cache.incr(self.key)
        except ValueError:  # vừa hết hạn giữa chừng
            cache.set(self.key, 1, self.window)

    def succeeded(self):
        cache.delete(self.key)
