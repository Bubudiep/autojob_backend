"""Báo cáo tháng này của người tuyển (trang chủ): người do chính họ tuyển (`recruiter_staff`).

- working: đang đi làm tính đến hôm nay.
- Lần vào làm trong tháng (từ ngày 1 đến hôm nay) xếp theo lịch sử trước đó của NLĐ trong công ty, dù ai tuyển:
  - new: chưa từng đi làm lần nào.
  - transferred: đã từng đi làm, nay sang nhà máy chưa từng làm.
  - returned: quay lại nhà máy từng làm.

Mỗi loại đếm theo người, không theo lượt; một người vừa mới vừa chuyển trong cùng tháng có mặt ở cả hai loại.
"""

from collections import defaultdict
from datetime import date

from django.db.models import Q

from .models import EmploymentHistory

KINDS = ("working", "new", "transferred", "returned")


def _row(h, previous=None) -> dict:
    return {
        "id": h.pk, "worker": h.worker_id, "full_name": h.worker.full_name or h.worker_name_snapshot,
        "employee_code": h.employee_code, "factory": h.factory.name, "join_date": h.join_date,
        "leave_date": h.leave_date, "previous_factory": previous.factory.name if previous else "",
    }


def is_recruiter(company, user) -> bool:
    return EmploymentHistory.objects.filter(company=company, recruiter_staff=user).exists()


def build(company, user, today: date) -> dict[str, list[dict]]:
    start = today.replace(day=1)
    histories = EmploymentHistory.objects.filter(company=company).select_related("worker", "factory")
    mine = histories.filter(recruiter_staff=user, join_date__lte=today).order_by("-join_date", "-created_at")
    joined = list(mine.filter(join_date__gte=start))

    by_worker: dict[int, list] = defaultdict(list)
    for h in histories.filter(worker_id__in={h.worker_id for h in joined}).order_by("join_date", "created_at"):
        by_worker[h.worker_id].append(h)

    # worker → dòng mới nhất (duyệt từ mới đến cũ)
    groups: dict[str, dict[int, dict]] = {kind: {} for kind in KINDS}
    for h in mine.filter(Q(leave_date__isnull=True) | Q(leave_date__gt=today)):
        groups["working"].setdefault(h.worker_id, _row(h))
    for h in joined:
        before = [p for p in by_worker[h.worker_id] if (p.join_date, p.created_at) < (h.join_date, h.created_at)]
        if not before:
            kind = "new"
        elif any(p.factory_id == h.factory_id for p in before):
            kind = "returned"
        else:
            kind = "transferred"
        groups[kind].setdefault(h.worker_id, _row(h, before[-1] if before else None))
    return {kind: list(rows.values()) for kind, rows in groups.items()}
