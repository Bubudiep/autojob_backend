from rest_framework.exceptions import Throttled
from rest_framework.views import exception_handler as drf_exception_handler


def exception_handler(exc, context):
    """Như mặc định của DRF, chỉ Việt hoá thông báo 429 (vượt giới hạn request, xem apps/core/throttles.py)."""
    # wait = None: Throttled tự raise kèm thông báo riêng (vd khoá đăng nhập ở accounts/guard.py) → giữ nguyên
    if isinstance(exc, Throttled) and exc.wait is not None:
        exc = Throttled(wait=exc.wait, detail=f"Bạn thao tác quá nhanh, vui lòng thử lại sau {max(int(exc.wait), 1)} giây.")
    return drf_exception_handler(exc, context)
