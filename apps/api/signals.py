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

from .resources import RESOURCES

log = logging.getLogger(__name__)

EXTRA_KEYS = {
    CompanyFile: "files",
    User: "members",
    Profile: "members",
    CompanySettings: "settings",
    Company: "company",
}
MODEL_KEYS = {**{r.model: r.key for r in RESOURCES}, **EXTRA_KEYS}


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

    def send():
        try:
            notify_company(company_id, f"{key}.{action}", payload)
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
