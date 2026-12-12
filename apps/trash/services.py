"""Xoá vào mục "Đã xoá" / khôi phục / xoá vĩnh viễn.

`move_to_trash` dùng chính Collector của Django (thứ `Model.delete()` dùng) để biết hết những gì sẽ bị xoá
dây chuyền (CASCADE) và những khoá ngoại sẽ bị đặt NULL (SET_NULL), chụp lại toàn bộ rồi mới xoá.
`restore` tạo lại đúng các bản ghi đó (giữ nguyên id) và đặt lại khoá ngoại. File trên đĩa của CompanyFile
được giữ tới khi xoá vĩnh viễn.
"""

import json

from django.core import serializers
from django.core.files.storage import default_storage
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, router, transaction
from django.db.models.deletion import Collector, ProtectedError, RestrictedError
from django.apps import apps as django_apps
from django.utils import timezone
from rest_framework.exceptions import ValidationError

from apps.companies.models import CompanyFile

from .models import DeletedRecord


def _json(value):
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


def _blocked_message(error) -> str:
    objs = list(getattr(error, "protected_objects", None) or getattr(error, "restricted_objects", None) or [])
    names = sorted({str(o._meta.verbose_name) for o in objs})
    detail = f": {', '.join(names)}" if names else ""
    return f"Không xoá được vì còn {len(objs)} dữ liệu khác đang dùng bản ghi này{detail}. Hãy xử lý các dữ liệu đó trước."


def describe(instance) -> str:
    """Tên dễ đọc của bản ghi: __str__ nếu model có định nghĩa, không thì ghép từ các field thường gặp."""
    text = str(instance)
    if not text.endswith(f"object ({instance.pk})"):
        return text[:500]
    parts = []
    for name in ("full_name", "worker_name", "name", "title", "original_name", "content", "reason"):
        value = getattr(instance, name, "")
        if value:
            parts.append(str(value))
            break
    worker = getattr(instance, "worker", None) if hasattr(instance, "worker_id") else None
    if worker is not None and str(worker) not in parts:
        parts.append(str(worker))
    for name in ("amount", "date", "month"):
        value = getattr(instance, name, None)
        if value not in (None, ""):
            parts.append(f"{value:,}".replace(",", ".") if name == "amount" else str(value))
            break
    return (" · ".join(parts) or f"#{instance.pk}")[:500]


def _instances(objs):
    return list(objs) if not hasattr(objs, "_meta") else [objs]


def move_to_trash(request, collection: str, instance) -> DeletedRecord:
    """Chụp lại `instance` + mọi thứ bị xoá theo, rồi xoá. Bản ghi đang được dữ liệu khác PROTECT → lỗi 400."""
    using = router.db_for_write(type(instance), instance=instance)
    collector = Collector(using=using, origin=instance)
    try:
        collector.collect([instance])
    except (ProtectedError, RestrictedError) as error:
        raise ValidationError({"detail": _blocked_message(error)}) from error
    collector.sort()

    # Thứ tự tạo lại = ngược thứ tự xoá (cha trước con); bản ghi "fast delete" luôn là lá → để cuối.
    creation: list = []
    for model, objs in reversed(list(collector.data.items())):
        creation.extend(objs)
    for qs in collector.fast_deletes:
        creation.extend(_instances(qs))

    nulled = []
    for (field, _value), batches in collector.field_updates.items():
        for batch in batches:
            for obj in _instances(batch):
                nulled.append({"model": obj._meta.label_lower, "pk": obj.pk, "field": field.attname,
                               "value": getattr(obj, field.attname)})

    files = []
    for obj in creation:
        if isinstance(obj, CompanyFile) and obj.file:
            obj._trash_keep_file = True  # signal post_delete không xoá file trên đĩa
            files.append(obj.file.name)

    with transaction.atomic(using=using):
        record = DeletedRecord.objects.create(
            company=request.company,
            collection=collection,
            model_label=instance._meta.label_lower,
            object_pk=str(instance.pk),
            title=describe(instance),
            snapshot=_json(serializers.serialize("python", creation)),
            nulled=_json(nulled),
            files=files,
            related_count=len(creation) - 1,
            deleted_by=request.user,
            deleted_by_role=getattr(request, "role", "") or "",
        )
        collector.delete()
    return record


def restore(request, record: DeletedRecord) -> None:
    if record.restored_at:
        raise ValidationError({"detail": "Bản ghi này đã được khôi phục."})
    try:
        with transaction.atomic():
            for obj in serializers.deserialize("python", record.snapshot):
                if getattr(obj.object, "company_id", request.company.id) != request.company.id:
                    raise ValidationError({"detail": "Dữ liệu không thuộc công ty này."})
                obj.save()
            for n in record.nulled:
                model = django_apps.get_model(n["model"])
                model._base_manager.filter(pk=n["pk"], **{n["field"]: None}).update(**{n["field"]: n["value"]})
            record.restored_at = timezone.now()
            record.restored_by = request.user
            record.save(update_fields=["restored_at", "restored_by", "updated_at"])
    except IntegrityError as error:
        raise ValidationError(
            {"detail": f"Không khôi phục được vì trùng / xung đột với dữ liệu hiện tại ({error.__class__.__name__})."}
        ) from error


def purge(record: DeletedRecord) -> None:
    """Xoá vĩnh viễn: bỏ bản chụp + xoá file trên đĩa (nếu chưa khôi phục)."""
    if not record.restored_at:
        for name in record.files:
            try:
                default_storage.delete(name)
            except OSError:
                pass
    record.delete()
