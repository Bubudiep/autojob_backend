"""Luật ghi chặt theo vai trò — chạy sau ResourcePermission / phạm vi staff, trước khi lưu.

- NLĐ / staff tạo mới: field "của quản trị" (trạng thái, ghi chú admin, giải ngân, thu hồi, ...) luôn về mặc định,
  client gửi gì cũng bị bỏ qua.
- Staff sửa: không được đổi field của quản trị (gửi lại đúng giá trị cũ thì không sao — form gửi cả bản ghi).
- Luồng trạng thái tạm ứng / khiếu nại / giữ lương theo rule PocketBase bản gốc (newJob schema).
"""

import re

from django.utils import timezone
from rest_framework.exceptions import PermissionDenied, ValidationError

from apps.accounts.models import User
from apps.approvals.models import Complaint
from apps.chat.models import ChatJoinRequest
from apps.payroll.models import Advance, SalaryHold
from apps.workforce.history_rules import enforce_history
from apps.workforce.models import EmploymentHistory, Factory, RecruitmentEntity, Worker

ADVANCE_ADMIN_FIELDS = ("admin_note", "resolved_at", "disbursed", "disbursed_at",
                        "recovery_status", "recovery_note", "recovered_at")
SALARY_HOLD_ADMIN_FIELDS = ("approved_by", "approved_at", "rejected_by", "rejected_at", "rejection_reason",
                            "disbursed_by", "disbursed_at")

# Field NLĐ tự tạo không được đặt
WORKER_CREATE_RESET = {
    Advance: ("status", "recruiter_note", *ADVANCE_ADMIN_FIELDS),
    Complaint: ("status", "admin_note", "resolved_at"),
    ChatJoinRequest: ("status", "handled_by", "handled_at"),
}
# Field staff tạo mới không được đặt
STAFF_CREATE_RESET = {
    Advance: ADVANCE_ADMIN_FIELDS,
    Complaint: ("status", "admin_note", "resolved_at"),
    Worker: ("user", "status", "chat_blocked", "approval_status", "bank_info_status"),
    SalaryHold: SALARY_HOLD_ADMIN_FIELDS,
}
# Field staff sửa không được đổi
STAFF_UPDATE_LOCKED = {
    Advance: ADVANCE_ADMIN_FIELDS,
    Worker: ("user", "status", "chat_blocked", "approval_status", "bank_info_status"),
    SalaryHold: SALARY_HOLD_ADMIN_FIELDS,
}

# Hạn mức theo gói dịch vụ: model → (thuộc tính Company, tên hiển thị)
PLAN_LIMITS = {
    Worker: ("max_workers", "người lao động"),
    Factory: ("max_factories", "nhà máy"),
    RecruitmentEntity: ("max_partners", "nhà chính / đối tác"),
}

# Giữ lương — admin: Đã nhận → Đã duyệt / Từ chối (kèm lý do); Đã duyệt → Đã chi
SALARY_HOLD_ADMIN_FLOW = {
    SalaryHold.Status.RECEIVED: {SalaryHold.Status.APPROVED, SalaryHold.Status.REJECTED},
    SalaryHold.Status.APPROVED: {SalaryHold.Status.DISBURSED},
}


def _default(model, name):
    field = model._meta.get_field(name)
    return field.get_default()


def _reset(model, data: dict, names) -> None:
    for name in names:
        if name in data:
            data[name] = _default(model, name)


def _changed(instance, data: dict, names) -> list[str]:
    out = []
    for name in names:
        if name not in data:
            continue
        new, old = data[name], getattr(instance, name)
        if getattr(new, "pk", new) != getattr(old, "pk", old):
            out.append(name)
    return out


def enforce(request, model, serializer) -> None:
    role = request.role
    data, instance = serializer.validated_data, serializer.instance
    is_create = instance is None
    if is_create and model in PLAN_LIMITS:
        _check_plan_limit(request.company, model)
    if model is Worker:
        _validate_worker_numbers(data)
    if model is EmploymentHistory and role != User.Role.WORKER:
        enforce_history(request, data, instance)

    if role == User.Role.WORKER:
        if is_create:
            _reset(model, data, WORKER_CREATE_RESET.get(model, ()))
        return

    if role == User.Role.STAFF:
        if is_create:
            _reset(model, data, STAFF_CREATE_RESET.get(model, ()))
        else:
            locked = _changed(instance, data, STAFF_UPDATE_LOCKED.get(model, ()))
            if locked:
                raise PermissionDenied(f"Chỉ quản trị mới được đổi: {', '.join(locked)}.")
        if model is Advance:
            _staff_advance(request, data, instance)
        elif model is Complaint and not is_create:
            raise PermissionDenied("Chỉ quản trị mới xử lý khiếu nại.")
        return

    # owner / admin
    if model is SalaryHold and not is_create:
        _admin_salary_hold(request, data, instance)
    elif model is Advance:
        _admin_advance(data, instance)


def _check_plan_limit(company, model) -> None:
    """Gói dịch vụ giới hạn số bản ghi (Plan.max_* / Company.max_*_override). Chỉ chặn tạo mới."""
    attr, label = PLAN_LIMITS[model]
    limit = getattr(company, attr)
    if limit is not None and model.objects.filter(company=company).count() >= limit:
        raise ValidationError({"detail": f"Công ty đã đạt giới hạn {limit} {label} của gói. Liên hệ để nâng gói."})


def _staff_advance(request, data: dict, instance) -> None:
    """Rule gốc: staff sửa đơn khi mình là người tuyển. Staff chỉ duyệt bước người tuyển, không duyệt / chi thay admin."""
    me = request.user
    status = data.get("status")
    recruiter = data.get("recruiter", instance.recruiter if instance else None)
    if "recruiter" in data and recruiter is not None and recruiter.pk != me.pk:
        if instance is None or recruiter.pk != instance.recruiter_id:
            raise PermissionDenied("Bạn chỉ ghi được chính mình là người tuyển.")

    if instance is None:
        if status in (None, Advance.Status.PENDING):
            return
        if status == Advance.Status.RECRUITER_APPROVED and recruiter is not None and recruiter.pk == me.pk:
            return
        raise PermissionDenied("Đơn ứng lương mới chỉ ở trạng thái Chờ duyệt hoặc Người tuyển đã duyệt (khi bạn là người tuyển).")

    mine = instance.recruiter_id == me.pk or (instance.recruiter_id is None and instance.requested_by_id == me.pk)
    if not mine:
        raise PermissionDenied("Chỉ người tuyển của đơn mới được sửa / duyệt.")
    if instance.status not in (Advance.Status.PENDING, Advance.Status.RECRUITER_APPROVED):
        raise PermissionDenied("Đơn đã được quản trị xử lý, không sửa được nữa.")
    if status is None or status == instance.status:
        return
    if instance.status == Advance.Status.PENDING and status in (Advance.Status.RECRUITER_APPROVED, Advance.Status.REJECTED):
        if status == Advance.Status.RECRUITER_APPROVED and recruiter is None:
            data["recruiter"] = me
        if status == Advance.Status.REJECTED:
            data["resolved_at"] = timezone.now()
        return
    raise PermissionDenied("Người tuyển chỉ chuyển đơn Chờ duyệt → Người tuyển đã duyệt / Từ chối.")


def _admin_salary_hold(request, data: dict, instance) -> None:
    status = data.get("status")
    if status is None or status == instance.status:
        return
    if status not in SALARY_HOLD_ADMIN_FLOW.get(instance.status, set()):
        raise ValidationError({"status": f"Không chuyển được từ {instance.get_status_display()} sang trạng thái này."})
    now, me = timezone.now(), request.user
    if status == SalaryHold.Status.APPROVED:
        data.update(approved_by=me, approved_at=now)
    elif status == SalaryHold.Status.REJECTED:
        reason = (data.get("rejection_reason") or "").strip()
        if not reason:
            raise ValidationError({"rejection_reason": "Cần nhập lý do từ chối."})
        data.update(rejected_by=me, rejected_at=now)
    elif status == SalaryHold.Status.DISBURSED:
        data.update(disbursed_by=me, disbursed_at=now)


ADVANCE_OPEN = (Advance.Status.PENDING, Advance.Status.RECRUITER_APPROVED)


def _admin_advance(data: dict, instance) -> None:
    """Luồng tạm ứng 3 bước (AJ-304): Chờ duyệt → Người tuyển đã duyệt → Đã duyệt / Từ chối → Đã chi → Thu hồi.

    Admin được duyệt thẳng từ Chờ duyệt. Đơn đã chốt (Đã duyệt / Từ chối) không quay lại trạng thái mở;
    chỉ chi tiền khi Đã duyệt; chỉ ghi thu hồi khi đã chi. Mốc thời gian do server ghi.
    """
    now = timezone.now()
    old_status = instance.status if instance else Advance.Status.PENDING
    status = data.get("status", old_status)
    if status != old_status:
        if old_status not in ADVANCE_OPEN:
            raise ValidationError({"status": "Đơn đã được xử lý (Đã duyệt / Từ chối), không đổi trạng thái được nữa."})
        if status in (Advance.Status.ACCEPTED, Advance.Status.REJECTED):
            data["resolved_at"] = now
    if status == Advance.Status.REJECTED and instance is not None and old_status != status \
            and not (data.get("admin_note") or instance.admin_note or "").strip():
        raise ValidationError({"admin_note": "Cần ghi lý do từ chối."})

    old_disbursed = bool(instance.disbursed) if instance else False
    disbursed = data.get("disbursed", old_disbursed)
    if disbursed and not old_disbursed:
        if status != Advance.Status.ACCEPTED:
            raise ValidationError({"disbursed": "Chỉ chi tiền cho đơn Đã duyệt."})
        data["disbursed_at"] = data.get("disbursed_at") or now
    if not disbursed and old_disbursed:
        old_recovery = instance.recovery_status if instance else "none"
        if data.get("recovery_status", old_recovery) not in ("", "none"):
            raise ValidationError({"disbursed": "Đơn đã ghi thu hồi, không huỷ chi được."})
        data["disbursed_at"] = None

    old_recovery = (instance.recovery_status if instance else "none") or "none"
    recovery = data.get("recovery_status", old_recovery) or "none"
    if recovery != old_recovery:
        if recovery != "none" and not disbursed:
            raise ValidationError({"recovery_status": "Chỉ ghi thu hồi cho đơn đã chi tiền."})
        data["recovered_at"] = now if recovery == "recovered" else None


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _validate_worker_numbers(data: dict) -> None:
    """Như form tạo nhanh NLĐ của bản gốc: SĐT đúng 10 số, CCCD đúng 12 số (CMND cũ 9 số). Lưu dạng chỉ có số.

    Chỉ kiểm tra field được gửi lên → dữ liệu import cũ chưa chuẩn vẫn sửa được field khác.
    """
    errors = {}
    if data.get("phone"):
        phone = _digits(data["phone"])
        if len(phone) != 10:
            errors["phone"] = "Số điện thoại phải có đúng 10 chữ số."
        data["phone"] = phone
    if data.get("cccd"):
        cccd = _digits(data["cccd"])
        if len(cccd) not in (9, 12):
            errors["cccd"] = "CCCD phải có đúng 12 chữ số (CMND cũ 9 số)."
        data["cccd"] = cccd
    if errors:
        raise ValidationError(errors)
