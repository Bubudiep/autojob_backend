from contextlib import contextmanager
from contextvars import ContextVar

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

_muted: ContextVar[bool] = ContextVar("realtime_muted", default=False)


def company_group(company_id: int) -> str:
    return f"company.{company_id}"


def is_muted() -> bool:
    return _muted.get()


@contextmanager
def muted():
    """Tắt bắn realtime trong khối lệnh (vd: import hàng loạt)."""
    token = _muted.set(True)
    try:
        yield
    finally:
        _muted.reset(token)


def notify_company(company_id: int, event: str, data: dict | None = None) -> None:
    """Gửi sự kiện realtime tới mọi client đang mở WebSocket của công ty.

    Gọi được từ view, signal, management command hoặc service ngoài (cùng REDIS_URL).
    """
    layer = get_channel_layer()
    if layer is None:
        return
    async_to_sync(layer.group_send)(
        company_group(company_id),
        {"type": "company.event", "event": event, "data": data or {}},
    )
