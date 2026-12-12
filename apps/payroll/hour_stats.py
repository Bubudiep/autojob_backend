"""Thống kê giờ công theo tháng, nhóm theo người tuyển (AJ-502) — chuyển từ `lib/hour-stats.ts` của bản gốc.

Mỗi NLĐ lấy đợt check công mới nhất của tháng (không có thì đợt check lương mới nhất):
- check công: tổng các bậc trong `summary` (r100…r390); summary trống thì cộng giờ HC + TC từng ngày.
- check lương: cộng giờ của các dòng lương có hệ số ≥ 100%.
Người tuyển lấy từ lịch sử đi làm trùng tháng (ưu tiên khớp mã NV + nhà máy của phiếu lương), không có thì lần mới nhất.
Staff chỉ thấy NLĐ do mình tuyển.
"""

from __future__ import annotations

import calendar
import re
from collections import defaultdict

from .excel_import import RATE_KEYS, norm
from .models import AttendanceItem, SalaryItem


def _num(v) -> float:
    try:
        return max(0.0, float(v or 0))
    except (TypeError, ValueError):
        return 0.0


def attendance_hours(item: AttendanceItem) -> float:
    summary = item.summary or {}
    if summary:
        total = sum(_num(summary.get(k)) for k in RATE_KEYS)
        if total > 0 or not item.rows:
            return total
    return sum(_num(r.get("hc_hours")) + _num(r.get("ot_hours")) for r in (item.rows or []))


def salary_hours(item: SalaryItem) -> float:
    total = 0.0
    for line in item.wage_lines or []:
        m = re.search(r"\d+(?:\.\d+)?", str(line.get("rate") or "").replace(",", "."))
        if m and float(m.group(0)) >= 100:
            total += _num(line.get("hours"))
    return total


def _latest(items) -> dict:
    out = {}
    for it in items:
        if it.worker_id and (it.worker_id not in out or it.round_no > out[it.worker_id].round_no):
            out[it.worker_id] = it
    return out


def _pick_history(histories, month: str, salary: SalaryItem | None):
    y, m = map(int, month.split("-"))
    start, end = f"{month}-01", f"{month}-{calendar.monthrange(y, m)[1]:02d}"
    overlap = [h for h in histories
               if h.join_date.isoformat() <= end and (h.leave_date is None or h.leave_date.isoformat() >= start)]
    candidates = overlap or histories
    personal = (salary.personal or {}) if salary else {}
    code, company = norm(personal.get("employee_code")), norm(personal.get("company"))
    if code:
        for h in candidates:
            if norm(h.employee_code) == code and (not company or norm(h.factory.name) == company):
                return h
    return max(candidates, key=lambda h: h.join_date, default=None)


def build(company, month: str, staff_user=None) -> dict:
    from apps.workforce.models import EmploymentHistory

    att = _latest(AttendanceItem.objects.filter(company=company, month=month).select_related("worker"))
    sal = _latest(SalaryItem.objects.filter(company=company, month=month).select_related("worker"))
    worker_ids = set(att) | set(sal)
    histories = defaultdict(list)
    for h in EmploymentHistory.objects.filter(company=company, worker_id__in=worker_ids).select_related(
            "factory", "recruiter_staff", "recruiter_partner"):
        histories[h.worker_id].append(h)

    rows = []
    for wid in worker_ids:
        a, s = att.get(wid), sal.get(wid)
        item = a or s
        h = _pick_history(histories.get(wid, []), month, s)
        if h is not None and h.recruiter_partner_id:
            rtype, rid, rname = "partner", f"partner:{h.recruiter_partner_id}", h.recruiter_partner.name
        elif h is not None and h.recruiter_staff_id:
            u = h.recruiter_staff
            rtype, rid, rname = "internal", f"internal:{u.pk}", u.full_name or u.username
        else:
            rtype, rid, rname = "unassigned", "", "Chưa gắn người tuyển"
        if staff_user is not None and rid != f"internal:{staff_user.pk}":
            continue
        personal = (s.personal or {}) if s else {}
        rows.append({
            "worker": wid,
            "full_name": item.worker.full_name or "NLĐ chưa xác định",
            "employee_code": (h.employee_code if h else "") or personal.get("employee_code") or "",
            "factory_name": (h.factory.name if h else "") or personal.get("company") or "Chưa có nhà máy",
            "recruiter_id": rid, "recruiter_name": rname, "recruiter_type": rtype,
            "source": "attendance" if a else "salary",
            "round_no": item.round_no,
            "hours": round(attendance_hours(a) if a else salary_hours(s), 2),
        })
    rows.sort(key=lambda r: (norm(r["recruiter_name"]), norm(r["full_name"])))

    groups: dict[str, dict] = {}
    for r in rows:
        g = groups.setdefault(r["recruiter_id"] or "unassigned", {
            "recruiter_id": r["recruiter_id"], "recruiter_name": r["recruiter_name"],
            "recruiter_type": r["recruiter_type"], "hours": 0.0, "workers": 0,
        })
        g["hours"] = round(g["hours"] + r["hours"], 2)
        g["workers"] += 1
    return {
        "month": month,
        "rows": rows,
        "groups": sorted(groups.values(), key=lambda g: (-g["hours"], norm(g["recruiter_name"]))),
        "total_hours": round(sum(r["hours"] for r in rows), 2),
    }
