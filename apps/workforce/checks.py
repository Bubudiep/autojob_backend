"""Kiểm tra lực lượng lao động trên dashboard (AJ-501) — chuyển từ `lib/workforce-other-stats.ts` bản gốc.

- cccd_duplicates: 1 CCCD (snapshot ở lịch sử đi làm) làm ở ≥ 2 nhà máy trong tháng (tháng này / tháng trước).
- cccd_completion: 7 ngày gần nhất, lịch sử vào làm trong ngày đã có đủ ảnh CCCD 2 mặt chưa.
- employee_code_duplicates: mã NV dùng ở ≥ 2 lịch sử còn làm hoặc nghỉ trong 90 ngày.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, timedelta

from django.db.models import CharField, Count, F, Func, Q, Value
from django.db.models.functions import Left, Length, Trim


def month_period(today: date, offset: int) -> tuple[date, date]:
    y, m = today.year, today.month + offset
    while m < 1:
        y, m = y - 1, m + 12
    return date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])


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


def _cccd_groups(histories, start: date, end: date) -> list[dict]:
    """Nhóm theo 12 số đầu CCCD ngay trong SQL, chỉ nạp chi tiết của các nhóm ≥ 2 nhà máy."""
    digits = Func(F("worker_cccd_snapshot"), Value(r"\D"), Value(""), Value("g"), function="regexp_replace",
                  output_field=CharField())
    base = (histories.filter(join_date__lte=end).filter(Q(leave_date__isnull=True) | Q(leave_date__gt=start))
            .exclude(worker_cccd_snapshot="").annotate(dup_digits=digits).annotate(dup_len=Length("dup_digits"))
            .filter(dup_len__gte=12).annotate(dup_cccd=Left("dup_digits", 12)))
    keys = list(base.values("dup_cccd").annotate(nf=Count("factory", distinct=True)).filter(nf__gte=2)
                .values_list("dup_cccd", flat=True))
    if not keys:
        return []
    by_cccd: dict[str, list] = defaultdict(list)
    for h in base.filter(dup_cccd__in=keys).select_related("factory"):
        by_cccd[h.dup_cccd].append(h)
    groups = []
    for cccd, items in by_cccd.items():
        factories = {h.factory_id for h in items if h.factory_id}
        details = _sort_details([_detail(h) for h in items])
        groups.append({"cccd": cccd, "full_name": details[0]["full_name"], "count": len(items),
                       "factory_count": len(factories), "details": details})
    groups.sort(key=lambda g: (-g["count"], g["full_name"].lower(), g["cccd"]))
    return groups


def _code_groups(histories, until: date, cutoff: date) -> list[dict]:
    """Mã NV dùng ở ≥ 2 lịch sử (còn làm hoặc nghỉ sau `cutoff`), gom nhóm trong SQL."""
    base = (histories.filter(join_date__lte=until).filter(Q(leave_date__isnull=True) | Q(leave_date__gt=cutoff))
            .annotate(dup_code=Trim("employee_code")).exclude(dup_code=""))
    keys = list(base.values("dup_code").annotate(n=Count("id")).filter(n__gte=2).values_list("dup_code", flat=True))
    if not keys:
        return []
    by_code: dict[str, list] = defaultdict(list)
    for h in base.filter(dup_code__in=keys).select_related("factory"):
        by_code[h.dup_code].append(h)
    groups = [{"employee_code": code, "count": len(items),
               "factory_count": len({h.factory_id for h in items if h.factory_id}),
               "details": _sort_details([_detail(h) for h in items])} for code, items in by_code.items()]
    groups.sort(key=lambda g: (-g["count"], g["employee_code"]))
    return groups


def build(histories, today: date | None = None, month_offset: int = 0) -> dict:
    """histories: queryset EmploymentHistory đã lọc theo công ty / phạm vi staff.

    Không nạp toàn bộ lịch sử vào Python (134k dòng ≈ 10 giây): nhóm trùng tính bằng SQL, chỉ lấy chi tiết
    của các nhóm trùng và lịch sử vào làm trong 7 ngày."""
    today = today or date.today()
    start, end = month_period(today, month_offset)
    week = [today - timedelta(days=i) for i in range(6, -1, -1)]
    cutoff = today - timedelta(days=90)

    by_day: dict[date, list] = defaultdict(list)
    for h in (histories.filter(join_date__gte=week[0], join_date__lte=today)
              .select_related("factory", "recruiter_staff", "recruiter_partner", "cccd_version")):
        by_day[h.join_date].append(h)

    days = []
    for d in week:
        items = [{**_detail(h), "recruiter": _recruiter(h),
                  "has_images": bool(h.cccd_version_id and h.cccd_version.front_image_id and h.cccd_version.back_image_id)}
                 for h in by_day.get(d, [])]
        items.sort(key=lambda i: (i["has_images"], i["full_name"].lower()))
        done = sum(1 for i in items if i["has_images"])
        days.append({"date": d, "total": len(items), "completed": done,
                     "rate": round(done / len(items) * 100, 1) if items else None, "items": items})

    return {"month": {"start": start, "end": end}, "cccd_duplicates": _cccd_groups(histories, start, end),
            "employee_code_duplicates": _code_groups(histories, max(end, today), cutoff), "cccd_completion": days}
