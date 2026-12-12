"""Tự ghi nhật ký thao tác (AJ-109) — thay cho việc gọi `createStaffActionLog` rải rác ở bản gốc.

ResourceViewSet gọi `record(...)` sau mỗi lần tạo / sửa / xoá của owner, admin, staff
(NLĐ tự thao tác dữ liệu của mình thì không ghi, giống bản gốc chỉ log thao tác staff / admin).

- create: `after` = bản ghi mới; update: `before` / `after` chỉ gồm các trường thay đổi;
  delete: `before` = bản ghi trước khi xoá.
- `target_user` = tài khoản NLĐ liên quan (hồ sơ NLĐ → user; bản ghi có `worker` → worker.user; có `user` → user).
- Quản trị nền tảng vào chế độ quản trị: ghi chú "Chế độ quản trị nền tảng".
- Ghi log trong cùng transaction với thao tác: thao tác lỗi thì không có log.
"""

import json

from django.core.serializers.json import DjangoJSONEncoder

from apps.accounts.clients import access_grant

from .models import StaffActionLog

ACTIONS = {"create": StaffActionLog.Action.CREATE, "update": StaffActionLog.Action.UPDATE,
           "delete": StaffActionLog.Action.DELETE}
LOGGED_ROLES = {"owner", "admin", "staff"}
SKIP_FIELDS = {"updated_at", "created_at"}


def snapshot(data) -> dict | None:
    """Dữ liệu serializer → dict JSON thuần (Decimal, date, UUID … thành chuỗi)."""
    if data is None:
        return None
    return json.loads(json.dumps(dict(data), cls=DjangoJSONEncoder))


def diff(before: dict, after: dict) -> tuple[dict, dict]:
    keys = [k for k in after if k not in SKIP_FIELDS and before.get(k) != after.get(k)]
    return {k: before.get(k) for k in keys}, {k: after.get(k) for k in keys}


def target_user_id(instance) -> int | None:
    from apps.accounts.models import User
    from apps.workforce.models import Worker

    if isinstance(instance, User):  # tài khoản (members)
        return instance.pk
    if isinstance(instance, Worker):
        return instance.user_id
    worker = getattr(instance, "worker", None) if hasattr(type(instance), "worker") else None
    if worker is not None:
        return worker.user_id
    return getattr(instance, "user_id", None)


def record(request, collection: str, action: str, instance, before=None, after=None, record_id=None) -> None:
    if getattr(request, "role", None) not in LOGGED_ROLES:
        return
    before, after = snapshot(before), snapshot(after)
    if action == "update":
        before, after = diff(before or {}, after or {})
        if not after:
            return  # lưu lại nhưng không đổi gì
    try:
        target = target_user_id(instance)
    except Exception:  # noqa: BLE001 — quan hệ đã bị xoá
        target = None
    StaffActionLog.objects.create(
        company=request.company,
        actor=request.user,
        actor_role_snapshot=request.role,
        target_user_id=target,
        target_collection=collection,
        target_record=str(record_id or instance.pk or ""),
        action=ACTIONS[action],
        before=before or None,
        after=after or None,
        note="Chế độ quản trị nền tảng" if access_grant(getattr(request, "auth", None)) else "",
    )
