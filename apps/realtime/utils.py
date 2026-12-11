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


def notify_company(company_id: int, event: str, data: dict | None = None, audience: dict | None = None) -> None:
    """Gửi sự kiện realtime tới các client đang mở WebSocket của công ty.

    `audience` (consumer lọc theo từng kết nối trước khi gửi xuống trình duyệt):
      roles : vai trò nhận mọi sự kiện này (None = mọi vai trò)
      owner : user id được nhận thêm dù không thuộc `roles` (vd NLĐ chủ bản ghi)
      apps  : chỉ gửi khi công ty đang bật ít nhất 1 app trong danh sách (None = luôn)
    Mặc định (None) = chỉ quản trị công ty (owner/admin) — an toàn khi người gọi quên khai báo.
    """
    layer = get_channel_layer()
    if layer is None:
        return
    async_to_sync(layer.group_send)(
        company_group(company_id),
        {"type": "company.event", "event": event, "data": data or {},
         "audience": audience if audience is not None else {"roles": ["owner", "admin"]}},
    )
