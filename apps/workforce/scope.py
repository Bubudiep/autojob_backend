"""Phạm vi dữ liệu của staff (AJ-205) — port nguyên logic `staff-permissions.ts` của bản gốc (newJob) sang server.

Bản gốc không xét toàn bộ lịch sử đi làm mà chỉ tập lịch sử **staff tải về được** (`buildScopedHistoryFilter`):

    H = (nhà máy mình quản lý  AND  join_date ≤ hôm nay  AND  (chưa nghỉ  OR  leave_date ≥ hôm nay − 180))
        OR  recruiter_staff = mình

Mọi phép tính bên dưới đều chạy trên H của từng người lao động (giống bản gốc):

- **NVTD** (`isRecentRecruiter`): mình là người tuyển trong 3 lịch sử mới nhất của H.
- **QLNM** (`isWorkerInStaffScope`): lịch sử mới nhất trong H ở nhà máy mình quản lý còn làm, hoặc nghỉ ≤ 180 ngày.
- NLĐ trong phạm vi = NVTD hoặc QLNM. Hồ sơ chưa có lịch sử nào chỉ quản trị thấy.
- Lịch sử staff xem được (`canViewHistoryInStaffScope`): thuộc 3 lịch sử mới nhất do mình tuyển,
  hoặc ở nhà máy mình quản lý và còn làm / nghỉ ≤ 90 ngày.
- Xem chấm công / lương (`canViewPayroll`): NVTD, hoặc có lịch sử trong H ở nhà máy mình quản lý còn làm / nghỉ ≤ 90 ngày.
- Báo đi làm (`canUseEmploymentFactory`): nhà máy mình quản lý, hoặc cài đặt công ty cho staff chọn mọi nhà máy.

"Đang làm" = chưa có ngày nghỉ hoặc ngày nghỉ sau hôm nay (`deriveEmploymentStatus`).
Thứ tự "mới nhất": join_date ↓, created ↓, leave_date ↓ (`compareRecentHistories`).
"""

from dataclasses import dataclass, field
from datetime import date, timedelta

from django.core.cache import cache
from django.db.models import Q
from django.db.models.signals import post_delete, post_save
from django.utils import timezone

from .models import EmploymentHistory, FactoryManager

RECENT_RECRUITER_HISTORY_LIMIT = 3
SCOPE_WINDOW_DAYS = 180  # buildScopedHistoryFilter, isWorkerInStaffScope
RECENT_HISTORY_DAYS = 90  # isHistoryWithinLast90Days


@dataclass
class StaffScope:
    factories: set[int] = field(default_factory=set)  # nhà máy đang quản lý
    workers: set[int] = field(default_factory=set)  # NLĐ trong phạm vi
    histories: set[int] = field(default_factory=set)  # lịch sử đi làm xem được
    payroll_workers: set[int] = field(default_factory=set)  # NLĐ xem được chấm công / lương
    recruited_workers: set[int] = field(default_factory=set)  # NVTD (3 lịch sử gần nhất do mình tuyển)


def managed_factory_ids(company, user, today: date | None = None) -> set[int]:
    """`isFactoryAssignmentActive`: phân công không tắt và hôm nay nằm trong [active_from, active_to]."""
    today = today or timezone.localdate()
    return set(
        FactoryManager.objects.filter(company=company, staff=user)
        .exclude(status="inactive")
        .filter(Q(active_from__isnull=True) | Q(active_from__lte=today))
        .filter(Q(active_to__isnull=True) | Q(active_to__gte=today))
        .values_list("factory_id", flat=True)
    )


def _recency_key(h: dict):
    return (h["join_date"], h["created_at"], h["leave_date"] or date.min)


def _working(h: dict, today: date) -> bool:
    return h["leave_date"] is None or h["leave_date"] > today


def _within_90_days(h: dict, today: date) -> bool:
    if h["join_date"] > today:
        return False
    return h["leave_date"] is None or h["leave_date"] >= today - timedelta(days=RECENT_HISTORY_DAYS)


def staff_scope(company, user, today: date | None = None) -> StaffScope:
    """Cài đặt công ty bật / tắt từng nguồn: người mình tuyển (báo đi làm) và người ở nhà máy mình quản lý.
    `factories` luôn là nhà máy đang quản lý (dùng cho báo đi làm, quyền thêm NLĐ) dù có tắt nguồn QLNM."""
    from apps.companies.models import CompanySettings

    today = today or timezone.localdate()
    scope = StaffScope(factories=managed_factory_ids(company, user, today))
    cfg = CompanySettings.objects.filter(company=company).values(
        "staff_see_recruited", "staff_see_managed_factories"
    ).first() or {"staff_see_recruited": True, "staff_see_managed_factories": True}
    see_recruited, see_managed = cfg["staff_see_recruited"], cfg["staff_see_managed_factories"]
    if not (see_recruited or see_managed):
        return scope
    managed_factories = scope.factories if see_managed else set()

    visible = Q(recruiter_staff=user) if see_recruited else Q(pk__in=[])
    if managed_factories:
        visible |= (
            Q(factory_id__in=managed_factories, join_date__lte=today)
            & (Q(leave_date__isnull=True) | Q(leave_date__gte=today - timedelta(days=SCOPE_WINDOW_DAYS)))
        )
    rows = EmploymentHistory.objects.filter(company=company).filter(visible).values(
        "id", "worker_id", "factory_id", "recruiter_staff_id", "join_date", "leave_date", "created_at"
    )
    by_worker: dict[int, list[dict]] = {}
    for h in rows:
        by_worker.setdefault(h["worker_id"], []).append(h)

    cutoff = today - timedelta(days=SCOPE_WINDOW_DAYS)
    for worker_id, histories in by_worker.items():
        histories.sort(key=_recency_key, reverse=True)
        recent_mine = (
            {h["id"] for h in histories[:RECENT_RECRUITER_HISTORY_LIMIT] if h["recruiter_staff_id"] == user.id}
            if see_recruited else set()
        )
        managed = [h for h in histories if h["factory_id"] in managed_factories]

        in_scope = bool(recent_mine)
        if not in_scope and managed:
            latest = managed[0]
            in_scope = _working(latest, today) or latest["leave_date"] >= cutoff
        if not in_scope:
            continue

        scope.workers.add(worker_id)
        if recent_mine:
            scope.recruited_workers.add(worker_id)
        scope.histories |= recent_mine
        scope.histories |= {h["id"] for h in managed if _within_90_days(h, today)}
        if recent_mine or any(_within_90_days(h, today) for h in managed):
            scope.payroll_workers.add(worker_id)
    return scope


# --- Cache phạm vi staff ---------------------------------------------------------------------------------
# Tính phạm vi tốn ~50 ms với công ty vài chục nghìn lịch sử, và chạy ở gần như mọi request của staff → cache theo
# (công ty, staff, ngày). Mọi thay đổi lịch sử đi làm / phân công nhà máy / cài đặt công ty tăng "phiên bản phạm vi"
# của công ty nên cache cũ bị bỏ ngay; ghi hàng loạt không qua signal thì cache tự hết hạn sau SCOPE_CACHE_TTL.
SCOPE_CACHE_TTL = 120


def _version_key(company_id) -> str:
    return f"staffscope:ver:{company_id}"


def bump_scope_version(company_id) -> None:
    try:
        cache.incr(_version_key(company_id))
    except ValueError:
        cache.set(_version_key(company_id), 1, None)


def cached_staff_scope(company, user) -> StaffScope:
    today = timezone.localdate()
    version = cache.get(_version_key(company.pk), 0)
    key = f"staffscope:{company.pk}:{user.pk}:{today.isoformat()}:{version}"
    scope = cache.get(key)
    if scope is None:
        scope = staff_scope(company, user, today)
        cache.set(key, scope, SCOPE_CACHE_TTL)
    return scope


def _on_scope_change(sender, instance, **kwargs):
    if instance.company_id:
        bump_scope_version(instance.company_id)


def connect_scope_signals():
    from apps.companies.models import CompanySettings

    for model in (EmploymentHistory, FactoryManager, CompanySettings):
        post_save.connect(_on_scope_change, sender=model, dispatch_uid=f"staffscope:{model.__name__}:save")
        post_delete.connect(_on_scope_change, sender=model, dispatch_uid=f"staffscope:{model.__name__}:delete")


def request_staff_scope(request) -> StaffScope:
    """Tính 1 lần cho mỗi request (và cache giữa các request, xem `cached_staff_scope`)."""
    cached = getattr(request, "_staff_scope", None)
    if cached is None:
        cached = request._staff_scope = cached_staff_scope(request.company, request.user)
    return cached
