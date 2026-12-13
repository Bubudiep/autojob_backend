"""Chống spam API ở backend (bổ sung debounce ở frontend và limit_req theo IP ở nginx).

- `user`: mọi request của 1 tài khoản (chưa đăng nhập thì theo IP) — chặn script / tab treo gọi liên tục.
- `anon`: request chưa đăng nhập theo IP — chặn bot cào API công khai.
- `write`: chỉ đếm POST / PUT / PATCH / DELETE của 1 tài khoản — chặn bấm gửi liên tục, tạo đơn / tin nhắn hàng loạt.
- `heavy` (gắn riêng từng view): xuất Excel, nhập file — tốn CPU / RAM.
Bộ đếm nằm trong cache mặc định (Redis ở production → chung cho mọi worker uvicorn). Vượt giới hạn trả 429.
"""

from rest_framework.permissions import SAFE_METHODS
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle


class UserThrottle(UserRateThrottle):
    scope = "user"


class AnonThrottle(AnonRateThrottle):
    scope = "anon"


class WriteThrottle(UserRateThrottle):
    scope = "write"

    def allow_request(self, request, view):
        if request.method in SAFE_METHODS:
            return True
        return super().allow_request(request, view)


class HeavyThrottle(UserRateThrottle):
    scope = "heavy"


def heavy_throttles() -> list:
    """throttle_classes cho view nặng: giữ các throttle mặc định và thêm `heavy`."""
    from rest_framework.settings import api_settings

    return [*api_settings.DEFAULT_THROTTLE_CLASSES, HeavyThrottle]
