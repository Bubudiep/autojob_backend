"""Bắt sự kiện thay đổi dữ liệu → bắn WebSocket qua Channels tới đúng công ty.

Sự kiện: "<resource>.<created|updated|deleted>", data = {"resource", "action", "id"}.
Chỉ gửi ID, không gửi nội dung bản ghi: client tự refetch qua API (đã kiểm tra quyền),
nên NLĐ không nhận được dữ liệu của người khác qua socket.
Gửi sau khi transaction commit để client không đọc phải dữ liệu chưa ghi xong.
Tắt tạm bằng `with apps.realtime.utils.muted(): ...` (vd khi import hàng loạt).
"""

import logging

from django.db import transaction
from django.db.models.signals import m2m_changed, post_delete, post_save

from apps.accounts.models import Profile, User
from apps.companies.models import Company, CompanyFile, CompanySettings
from apps.realtime.utils import is_muted, notify_company
from apps.trash.models import DeletedRecord

from apps.modules.access import RESOURCE_APPS

from .resources import RESOURCES

log = logging.getLogger(__name__)

EXTRA_KEYS = {
    CompanyFile: "files",
    User: "members",
    Profile: "members",
    CompanySettings: "settings",
    Company: "company",
    DeletedRecord: "trash",  # mục Đã xoá: chỉ owner / admin nhận (audience mặc định)
}
MODEL_KEYS = {**{r.model: r.key for r in RESOURCES}, **EXTRA_KEYS}
BY_KEY = {r.key: r for r in RESOURCES}

ADMIN = ["owner", "admin"]
STAFF = ["owner", "admin", "staff"]


def _owner_user_id(instance, path: str | None):
    """User id của NLĐ sở hữu bản ghi theo `worker_path` (vd "worker__user" → instance.worker.user_id)."""
    if not path:
        return None
    try:
        obj = instance
        *parents, last = path.split("__")
        for part in parents:
            obj = getattr(obj, part, None)
            if obj is None:
                return None
        return getattr(obj, f"{last}_id", None)
    except Exception:  # noqa: BLE001 — bản ghi liên quan đã bị xoá
        return None


def audience_for(key: str, instance) -> dict:
    """Ai được nhận sự kiện: theo đúng quy tắc đọc của REST (resources.py / permissions.py).

    Không gửi gì mà REST không cho đọc: NLĐ chỉ nhận resource public hoặc bản ghi của chính mình,
    resource admin_only chỉ owner/admin, app đã tắt thì không ai nhận.
    """
    apps = list(RESOURCE_APPS.get(key, ())) or None
    res = BY_KEY.get(key)
    if res is not None:
        if res.admin_only:
            return {"roles": ADMIN, "owner": None, "apps": apps}
        if res.public:
            return {"roles": None, "owner": None, "apps": apps}
        return {"roles": STAFF, "owner": _owner_user_id(instance, res.worker_path), "apps": apps}
    if key == "files":  # NLĐ chỉ thấy file mình tải lên (giống /api/files/)
        return {"roles": STAFF, "owner": getattr(instance, "uploaded_by_id", None), "apps": apps}
    if key == "members":
        return {"roles": STAFF, "owner": _record_id(instance), "apps": apps}
    if key == "settings":
        return {"roles": STAFF, "owner": None, "apps": apps}
    if key == "company":  # tên / logo / theme: ai trong công ty cũng cần làm mới
        return {"roles": None, "owner": None, "apps": None}
    return {"roles": ADMIN, "owner": None, "apps": apps}


def _company_id(instance) -> int | None:
    if isinstance(instance, Company):
        return instance.pk
    if isinstance(instance, Profile):
        return instance.user.company_id
    return getattr(instance, "company_id", None)


def _record_id(instance):
    return instance.user_id if isinstance(instance, Profile) else instance.pk


def emit(instance, action: str) -> None:
    if is_muted():
        return
    key = MODEL_KEYS.get(type(instance))
    company_id = _company_id(instance)
    if key is None or company_id is None:
        return
    payload = {"resource": key, "action": action, "id": _record_id(instance)}
    audience = audience_for(key, instance)  # tính ngay (sau commit có thể đã mất quan hệ khi xoá)

    def send():
        try:
            notify_company(company_id, f"{key}.{action}", payload, audience)
        except Exception:  # noqa: BLE001 — realtime lỗi không được làm hỏng thao tác ghi
            log.exception("Không gửi được realtime %s.%s", key, action)

    transaction.on_commit(send)


def _on_save(sender, instance, created, raw=False, **kwargs):
    if not raw:
        emit(instance, "created" if created else "updated")


def _on_delete(sender, instance, **kwargs):
    emit(instance, "deleted")


def _on_m2m(sender, instance, action, **kwargs):
    if action in ("post_add", "post_remove", "post_clear") and type(instance) in MODEL_KEYS:
        emit(instance, "updated")


def connect_signals() -> None:
    for model in MODEL_KEYS:
        uid = f"realtime:{model._meta.label}"
        post_save.connect(_on_save, sender=model, dispatch_uid=f"{uid}:save")
        post_delete.connect(_on_delete, sender=model, dispatch_uid=f"{uid}:delete")
        for m2m in model._meta.many_to_many:
            through = m2m.remote_field.through
            if through._meta.auto_created:
                m2m_changed.connect(_on_m2m, sender=through, dispatch_uid=f"{uid}:{m2m.name}")
