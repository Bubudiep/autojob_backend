"""AJ-204: luật ghi lịch sử đi làm, theo employment.ts + employment-history-handler.ts bản gốc.

- Snapshot cá nhân (họ tên, CCCD, ngày sinh, địa chỉ, ngày cấp) chụp lúc vào làm; bỏ trống thì lấy từ hồ sơ NLĐ
  (getEmploymentPersonalSnapshot). Cần họ tên; CCCD nếu có phải 9 / 12 số (báo đi làm cho phép chưa có CCCD).
- Trạng thái suy ra từ ngày nghỉ: có ngày nghỉ ≤ hôm nay → Đã nghỉ, còn lại Đang làm (deriveEmploymentStatus).
- Ngày nghỉ không trước ngày vào.
- Mỗi NLĐ chỉ một lịch sử Đang làm (index unique của bản gốc) — báo lỗi rõ ràng thay vì lỗi DB.
- Thâm niên cộng dồn = tổng số ngày của các lần đi làm trước (calculateAccumulatedSeniority).
- Gắn phiên bản CCCD theo số CCCD snapshot (resolveHistoryCccdVersion / ensureCccdVersion).
"""

import re

from django.utils import timezone
from rest_framework.exceptions import ValidationError

from .models import CccdVersion, EmploymentHistory

SNAPSHOT_FROM_WORKER = {
    "worker_name_snapshot": "full_name",
    "worker_cccd_snapshot": "cccd",
    "worker_date_of_birth_snapshot": "date_of_birth",
    "worker_address_snapshot": "address",
    "cccd_issue_date": "cccd_issue_date",
}


def digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def derive_status(leave_date, today=None) -> str:
    today = today or timezone.localdate()
    return EmploymentHistory.Status.LEFT if leave_date and leave_date <= today else EmploymentHistory.Status.WORKING


def working_days(join_date, leave_date, today=None) -> int:
    end = leave_date or today or timezone.localdate()
    return max(0, (end - join_date).days) if join_date else 0


def accumulated_seniority(worker, join_date, exclude_pk=None, today=None) -> int:
    qs = EmploymentHistory.objects.filter(worker=worker, join_date__lt=join_date)
    if exclude_pk:
        qs = qs.exclude(pk=exclude_pk)
    return sum(working_days(h.join_date, h.leave_date, today) for h in qs.only("join_date", "leave_date"))


def ensure_cccd_version(company, worker, number: str) -> CccdVersion:
    """Một phiên bản cho mỗi (NLĐ, số CCCD); tạo mới thì thành phiên bản đang dùng."""
    versions = CccdVersion.objects.filter(company=company, worker=worker)
    found = next((v for v in versions if digits(v.cccd_number) == number), None)
    if found is not None:
        return found
    versions.filter(is_current=True).update(is_current=False)
    return CccdVersion.objects.create(company=company, worker=worker, cccd_number=number, is_current=True)


def enforce_history(request, data: dict, instance) -> None:
    is_create = instance is None
    worker = data.get("worker") or (instance.worker if instance else None)
    if worker is None:
        return

    if is_create:
        for field, source in SNAPSHOT_FROM_WORKER.items():
            if data.get(field) in (None, ""):
                data[field] = getattr(worker, source) or (None if "date" in field else "")
        if not data.get("hometown_snapshot") and data.get("worker_address_snapshot"):
            data["hometown_snapshot"] = data["worker_address_snapshot"]

    def cur(name):
        return data[name] if name in data else getattr(instance, name, None)

    errors = {}
    if not (cur("worker_name_snapshot") or "").strip():
        errors["worker_name_snapshot"] = "Thiếu họ tên của lịch sử đi làm (hồ sơ NLĐ cũng chưa có)."
    cccd_changed = "worker_cccd_snapshot" in data and (
        is_create or digits(data["worker_cccd_snapshot"]) != digits(instance.worker_cccd_snapshot))
    cccd = digits(cur("worker_cccd_snapshot"))
    if cccd_changed and cccd and len(cccd) not in (9, 12):
        errors["worker_cccd_snapshot"] = "Số CMND/CCCD phải có đúng 9 hoặc 12 chữ số."
    join, leave = cur("join_date"), cur("leave_date")
    if join and leave and leave < join:
        errors["leave_date"] = "Ngày nghỉ không được trước ngày vào làm."
    if errors:
        raise ValidationError(errors)

    if "worker_cccd_snapshot" in data:
        data["worker_cccd_snapshot"] = cccd

    # trạng thái luôn theo ngày nghỉ
    if is_create or "leave_date" in data or "status" in data:
        data["status"] = derive_status(leave)
    if cur("status") == EmploymentHistory.Status.WORKING:
        other = EmploymentHistory.objects.filter(worker=worker, status=EmploymentHistory.Status.WORKING)
        if instance is not None:
            other = other.exclude(pk=instance.pk)
        other = other.select_related("factory").first()
        if other is not None:
            raise ValidationError({"leave_date": f"NLĐ đang làm ở {other.factory.name} (UID {other.uid or '—'}) — "
                                                 "báo nghỉ lần đó trước, hoặc nhập ngày nghỉ cho lần này."})

    if is_create or "join_date" in data:
        data["accumulated_seniority_days"] = accumulated_seniority(worker, join, instance.pk if instance else None)

    version = data.get("cccd_version")
    if version is not None and (version.worker_id != worker.pk or digits(version.cccd_number) != cccd):
        if not cccd_changed:
            raise ValidationError({"cccd_version": "Phiên bản CCCD không khớp người lao động hoặc số CCCD của lịch sử."})
        version = None
    if cccd and (cccd_changed or (is_create and version is None)):
        data["cccd_version"] = version or ensure_cccd_version(request.company, worker, cccd)
    elif cccd_changed and not cccd:
        data["cccd_version"] = None
