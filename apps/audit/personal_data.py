"""Dữ liệu cá nhân (AJ-604, Nghị định 13/2023/NĐ-CP): ghi lại ai xem CCCD / hồ sơ NLĐ, và xoá dữ liệu cá nhân.

- `log_access`: owner / admin / staff mở hồ sơ NLĐ, phiên bản CCCD hoặc ảnh CCCD → 1 dòng nhật ký
  `view_personal` (cùng người, cùng NLĐ, cùng loại trong 10 phút chỉ ghi 1 lần). NLĐ tự xem của mình không ghi.
- `erase_worker`: quản trị xoá dữ liệu cá nhân của 1 NLĐ theo yêu cầu: xoá trắng thông tin nhận diện,
  xoá hẳn ảnh CCCD (không vào mục Đã xoá), khoá tài khoản. Giữ lại số liệu công / lương / tạm ứng
  (nghĩa vụ kế toán) nhưng không còn gắn được với người thật ngoài mã UID.
"""

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from apps.accounts.clients import access_grant

from .models import StaffActionLog

LOGGED_ROLES = {"owner", "admin", "staff"}
DEDUP_WINDOW = timedelta(minutes=10)
ERASED_NAME = "Đã xoá dữ liệu cá nhân"

WHAT = {
    "worker": "Xem hồ sơ người lao động",
    "cccd_version": "Xem phiên bản CCCD",
    "cccd_image": "Xem ảnh CCCD",
}


def log_access(request, worker, what: str, record_id=None) -> None:
    if worker is None or getattr(request, "role", None) not in LOGGED_ROLES:
        return
    note = WHAT[what]
    if access_grant(getattr(request, "auth", None)):
        note += " (chế độ quản trị nền tảng)"
    recent = StaffActionLog.objects.filter(
        company=request.company, actor=request.user, action=StaffActionLog.Action.VIEW_PERSONAL,
        target_collection="workers", target_record=str(worker.pk), note=note,
        created_at__gte=timezone.now() - DEDUP_WINDOW,
    )
    if recent.exists():
        return
    StaffActionLog.objects.create(
        company=request.company, actor=request.user, actor_role_snapshot=request.role,
        target_user_id=worker.user_id, target_collection="workers", target_record=str(worker.pk),
        action=StaffActionLog.Action.VIEW_PERSONAL, note=note,
        after={"worker": worker.full_name, "uid": worker.uid, "record": str(record_id or worker.pk)},
    )


WORKER_BLANK = {
    "full_name": ERASED_NAME, "phone": "", "email": "", "gender": "", "date_of_birth": None, "address": "",
    "cccd": "", "cccd_issue_date": None, "bank_name": "", "bank_account_number": "", "bank_account_name": "",
    "bank_account_note": "", "bank_info": None, "bank_info_status": "", "extra": None, "status": "disabled",
}
HISTORY_BLANK = {
    "worker_name_snapshot": ERASED_NAME, "worker_cccd_snapshot": "", "worker_tax_code_snapshot": "",
    "hometown_snapshot": "", "worker_address_snapshot": "", "cccd_version": None,
}
PROFILE_BLANK = {
    "gender": "", "date_of_birth": None, "address": "", "hometown": "", "cccd": "", "cccd_issue_date": None,
    "bank_name": "", "bank_account_number": "", "bank_account_name": "", "avatar": None,
}


def delete_company_file(company_file) -> None:
    if company_file is None:
        return
    company_file.file.delete(save=False)
    company_file.delete()


@transaction.atomic
def erase_worker(request, worker) -> dict:
    from apps.accounts.models import Profile
    from apps.workforce.models import CccdVersion

    versions = list(CccdVersion.objects.filter(company=worker.company, worker=worker)
                    .select_related("front_image", "back_image"))
    images = [f for v in versions for f in (v.front_image, v.back_image) if f is not None]
    CccdVersion.objects.filter(pk__in=[v.pk for v in versions]).delete()
    histories = worker.employment_histories.update(**HISTORY_BLANK)
    # ảnh xoá sau transaction: lỗi giữa chừng thì không mất file mà dữ liệu vẫn còn
    transaction.on_commit(lambda: [delete_company_file(f) for f in images])

    for name, value in WORKER_BLANK.items():
        setattr(worker, name, value)
    worker.save()

    user = worker.user
    if user is not None and user.role == "worker":
        profile = Profile.objects.filter(user=user).select_related("avatar").first()
        if profile is not None:
            avatar = profile.avatar
            for name, value in PROFILE_BLANK.items():
                setattr(profile, name, value)
            profile.save()
            transaction.on_commit(lambda: delete_company_file(avatar))
        user.full_name, user.email, user.phone, user.is_active = ERASED_NAME, "", "", False
        user.set_unusable_password()
        user.save()
        from oauth2_provider.models import AccessToken, RefreshToken

        AccessToken.objects.filter(user=user).delete()
        RefreshToken.objects.filter(user=user).delete()

    summary = {"cccd_versions": len(versions), "images": len(images), "histories": histories,
               "account_locked": bool(user is not None and user.role == "worker")}
    StaffActionLog.objects.create(
        company=request.company, actor=request.user, actor_role_snapshot=request.role,
        target_user_id=worker.user_id, target_collection="workers", target_record=str(worker.pk),
        action=StaffActionLog.Action.ERASE_PERSONAL, after=summary,
        note=(request.data.get("reason") or "").strip()[:500],
    )
    return summary
