"""Kiểm tra lực lượng lao động trên dashboard (AJ-501) — chuyển từ `lib/workforce-other-stats.ts` bản gốc.

- cccd_duplicates: 1 CCCD (snapshot ở lịch sử đi làm) làm ở ≥ 2 nhà máy trong tháng (tháng này / tháng trước).
- cccd_completion: 7 ngày gần nhất, lịch sử vào làm trong ngày đã có đủ ảnh CCCD 2 mặt chưa.
- employee_code_duplicates: mã NV dùng ở ≥ 2 lịch sử còn làm hoặc nghỉ trong 90 ngày.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, timedelta


def month_period(today: date, offset: int) -> tuple[date, date]:
    y, m = today.year, today.month + offset
    while m < 1:
        y, m = y - 1, m + 12
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


def _cccd12(value: str) -> str:
    digits = "".join(ch for ch in value or "" if ch.isdigit())
    return digits[:12] if len(digits) >= 12 else ""


def _recruiter(h) -> str:
    if h.recruiter_staff_id:
        return h.recruiter_staff.full_name or h.recruiter_staff.username
    if h.recruiter_partner_id:
        return h.recruiter_partner.name
    return "Chưa có người tuyển"


def _detail(h) -> dict:
    return {"id": h.pk, "worker": h.worker_id, "full_name": h.worker_name_snapshot or "Thiếu thông tin",
            "employee_code": h.employee_code or "—", "factory": h.factory.name if h.factory_id else "Chưa có nhà máy",
            "join_date": h.join_date, "leave_date": h.leave_date}


def _sort_details(rows: list[dict]) -> list[dict]:
    return sorted(rows, key=lambda d: d["join_date"] or date.min, reverse=True)


def build(histories, today: date | None = None, month_offset: int = 0) -> dict:
    """histories: queryset EmploymentHistory đã lọc theo công ty / phạm vi staff."""
    today = today or date.today()
    start, end = month_period(today, month_offset)
    week = [today - timedelta(days=i) for i in range(6, -1, -1)]
    cutoff = today - timedelta(days=90)
    rows = list(histories.select_related("factory", "recruiter_staff", "recruiter_partner", "cccd_version")
                .filter(join_date__lte=max(end, today)))

    by_cccd: dict[str, list] = defaultdict(list)
    by_code: dict[str, list] = defaultdict(list)
    by_day: dict[date, list] = defaultdict(list)
    for h in rows:
        cccd = _cccd12(h.worker_cccd_snapshot)
        if cccd and h.join_date <= end and (h.leave_date is None or h.leave_date > start):
            by_cccd[cccd].append(h)
        code = (h.employee_code or "").strip()
        if code and (h.leave_date is None or h.leave_date > cutoff):
            by_code[code].append(h)
        if week[0] <= h.join_date <= today:
            by_day[h.join_date].append(h)

    cccd_groups = []
    for cccd, items in by_cccd.items():
        factories = {h.factory_id for h in items if h.factory_id}
        if len(factories) >= 2:
            details = _sort_details([_detail(h) for h in items])
            cccd_groups.append({"cccd": cccd, "full_name": details[0]["full_name"], "count": len(items),
                                "factory_count": len(factories), "details": details})
    cccd_groups.sort(key=lambda g: (-g["count"], g["full_name"].lower(), g["cccd"]))

    code_groups = []
    for code, items in by_code.items():
        if len(items) >= 2:
            code_groups.append({"employee_code": code, "count": len(items),
                                "factory_count": len({h.factory_id for h in items if h.factory_id}),
                                "details": _sort_details([_detail(h) for h in items])})
    code_groups.sort(key=lambda g: (-g["count"], g["employee_code"]))

    days = []
    for d in week:
        items = [{**_detail(h), "recruiter": _recruiter(h),
                  "has_images": bool(h.cccd_version_id and h.cccd_version.front_image_id and h.cccd_version.back_image_id)}
                 for h in by_day.get(d, [])]
        items.sort(key=lambda i: (i["has_images"], i["full_name"].lower()))
        done = sum(1 for i in items if i["has_images"])
        days.append({"date": d, "total": len(items), "completed": done,
                     "rate": round(done / len(items) * 100, 1) if items else None, "items": items})

    return {"month": {"start": start, "end": end}, "cccd_duplicates": cccd_groups,
            "employee_code_duplicates": code_groups, "cccd_completion": days}
