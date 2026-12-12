"""Giờ công theo tháng + xếp hạng (AJ-303 / AJ-502) — chuyển từ `employee-monthly-hours.ts` của bản gốc.

Nhập Excel: mỗi dòng = 1 lịch sử đi làm (UID lịch sử + Mã NV) × 1 tháng, số giờ HC / TC.
- `preview`: kiểm tra, báo dòng lỗi và dòng nào sẽ tạo mới / cập nhật (kèm số cũ).
- `commit`: ghi các dòng hợp lệ.
Xếp hạng giờ công: cộng giờ trong khoảng tháng, lọc nhà máy / mã NV / tên / trạng thái (theo lần đi làm mới nhất).
Xếp hạng thâm niên: lần đi làm mới nhất của mỗi người, đang làm, không qua đối tác; ngày = cộng dồn + ngày lần này.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from django.db import transaction
from rest_framework.exceptions import ValidationError

from apps.workforce.models import EmploymentHistory

from .excel_import import EXCEL_EPOCH, norm, read_rows, text
from .models import EmployeeMonthlyHours

MAX_IMPORT_ROWS = 5_000
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")

COLUMNS = {
    "history_uid": ["uid lich su", "ma lich su", "history uid", "history_uid"],
    "employee_code": ["ma nv", "ma nhan vien", "employee code", "employee_code"],
    "worker_name": ["ho ten", "ho ten tai thoi diem di lam", "worker name", "worker_name"],
    "factory_name": ["ten nha may", "nha may", "factory name", "factory_name"],
    "month": ["thang", "month"],
    "regular_hours": ["so gio hc", "gio hc", "hc", "regular hours", "regular_hours"],
    "overtime_hours": ["so gio tc", "gio tc", "tc", "overtime hours", "overtime_hours"],
}
LABELS = {"history_uid": "UID lịch sử", "employee_code": "Mã NV", "month": "Tháng",
          "regular_hours": "Số giờ HC", "overtime_hours": "Số giờ TC"}


def _col(row: dict, field: str):
    aliases = {norm(a) for a in COLUMNS[field]}
    for key, value in row.items():
        if norm(key) in aliases:
            return value
    return None


def excel_month(value) -> str:
    from datetime import datetime

    if isinstance(value, datetime | date):
        return f"{value.year}-{value.month:02d}"
    if isinstance(value, int | float) and not isinstance(value, bool) and value > 0:
        from datetime import timedelta

        d = EXCEL_EPOCH + timedelta(days=int(value))
        return f"{d.year}-{d.month:02d}"
    raw = str(value or "").strip()
    for pattern, (yi, mi) in ((r"^(\d{4})[-/](\d{1,2})$", (1, 2)), (r"^(\d{1,2})[-/](\d{4})$", (2, 1)),
                              (r"^\d{1,2}[-/](\d{1,2})[-/](\d{4})$", (2, 1))):
        if m := re.match(pattern, raw):
            year, month = int(m.group(yi)), int(m.group(mi))
            return f"{year}-{month:02d}" if 1 <= month <= 12 else ""
    return ""


def parse_hours(value) -> Decimal | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return Decimal(str(value)) if value >= 0 else None
    raw = re.sub(r"\s", "", str(value or ""))
    if not raw:
        return None
    if "," in raw and "." in raw:
        raw = raw.replace(".", "").replace(",", ".") if raw.rfind(",") > raw.rfind(".") else raw.replace(",", "")
    elif "," in raw:
        raw = raw.replace(",", "") if re.search(r",\d{3}$", raw) else raw.replace(",", ".")
    try:
        n = Decimal(raw)
    except ArithmeticError:
        return None
    return n if n >= 0 else None


def parse_rows(raw_rows: list[dict]) -> tuple[list[dict], list[dict]]:
    if not raw_rows:
        return [], [{"row": 1, "reason": "File không có dữ liệu."}]
    headers = {norm(k) for k in raw_rows[0]}
    missing = [f for f in LABELS if not any(norm(a) in headers for a in COLUMNS[f])]
    if missing:
        return [], [{"row": 1, "reason": f"Thiếu cột: {', '.join(LABELS[f] for f in missing)}."}]
    if len(raw_rows) > MAX_IMPORT_ROWS:
        return [], [{"row": 1, "reason": f"Tối đa {MAX_IMPORT_ROWS:,} dòng mỗi lần nhập."}]

    rows, errors, seen = [], [], {}
    for index, raw in enumerate(raw_rows, start=2):
        item = {
            "row": index,
            "history_uid": text(_col(raw, "history_uid")),
            "employee_code": text(_col(raw, "employee_code")),
            "worker_name": text(_col(raw, "worker_name")),
            "factory_name": text(_col(raw, "factory_name")),
            "month": excel_month(_col(raw, "month")),
            "regular_hours": parse_hours(_col(raw, "regular_hours")),
            "overtime_hours": parse_hours(_col(raw, "overtime_hours")),
        }
        bad = [label for field, label in (("history_uid", "UID lịch sử"), ("employee_code", "Mã NV"),
                                          ("month", "Tháng hợp lệ"), ("regular_hours", "Số giờ HC hợp lệ"),
                                          ("overtime_hours", "Số giờ TC hợp lệ")) if item[field] in ("", None)]
        if bad:
            errors.append({"row": index, "reason": f"Thiếu hoặc không hợp lệ: {', '.join(bad)}."})
            continue
        if item["regular_hours"] + item["overtime_hours"] <= 0:
            errors.append({"row": index, "reason": "Số giờ HC và TC không được đồng thời bằng 0."})
            continue
        seen.setdefault((item["history_uid"], item["month"]), []).append(item)
        rows.append(item)
    dup_rows = {i["row"] for group in seen.values() if len(group) > 1 for i in group}
    for r in sorted(dup_rows):
        errors.append({"row": r, "reason": "UID lịch sử và tháng bị trùng trong file."})
    return [r for r in rows if r["row"] not in dup_rows], errors


def import_hours(company, upload, commit: bool) -> dict:
    rows, errors = parse_rows(read_rows(upload))
    uids = {r["history_uid"] for r in rows}
    by_uid: dict[str, list[EmploymentHistory]] = {}
    for h in EmploymentHistory.objects.filter(company=company, uid__in=uids).select_related("factory"):
        by_uid.setdefault(h.uid, []).append(h)

    candidates = []
    for r in rows:
        matches = by_uid.get(r["history_uid"], [])
        if len(matches) != 1:
            why = "không duy nhất trong công ty" if matches else "không có trong công ty"
            errors.append({"row": r["row"], "reason": f'UID lịch sử "{r["history_uid"]}" {why}.'})
            continue
        h = matches[0]
        if norm(r["employee_code"]) != norm(h.employee_code):
            errors.append({"row": r["row"], "reason": f"Mã NV không khớp với lịch sử {r['history_uid']}."})
            continue
        candidates.append((r, h))

    existing = {
        (e.employment_history_id, e.month): e
        for e in EmployeeMonthlyHours.objects.filter(company=company, employment_history__in=[h for _, h in candidates])
    }
    preview = []
    for r, h in candidates:
        old = existing.get((h.id, r["month"]))
        preview.append({
            "row": r["row"], "history": h.id, "history_uid": h.uid, "employee_code": h.employee_code,
            "worker_name": h.worker_name_snapshot or r["worker_name"], "factory": h.factory.name, "month": r["month"],
            "regular_hours": float(r["regular_hours"]), "overtime_hours": float(r["overtime_hours"]),
            "action": "update" if old else "create",
            "previous": {"regular_hours": float(old.regular_hours), "overtime_hours": float(old.overtime_hours)} if old else None,
        })

    result = {"rows": preview, "errors": sorted(errors, key=lambda e: e["row"]),
              "created": sum(1 for p in preview if p["action"] == "create"),
              "updated": sum(1 for p in preview if p["action"] == "update"), "committed": False}
    if commit and preview:
        with transaction.atomic():
            for (r, h) in candidates:
                EmployeeMonthlyHours.objects.update_or_create(
                    company=company, employment_history=h, month=r["month"],
                    defaults={"regular_hours": r["regular_hours"], "overtime_hours": r["overtime_hours"]},
                )
        result["committed"] = True
    return result


# ----------------------------------------------------------------------------- xếp hạng
def _working(h: EmploymentHistory, today: date) -> bool:
    return h.leave_date is None or h.leave_date > today


def _latest_by_worker(histories) -> dict[int, EmploymentHistory]:
    latest: dict[int, EmploymentHistory] = {}
    for h in sorted(histories, key=lambda x: (x.join_date, x.created_at), reverse=True):
        latest.setdefault(h.worker_id, h)
    return latest


def hours_ranking(company, params, today: date) -> list[dict]:
    month_from, month_to = params.get("month_from", ""), params.get("month_to", "")
    if not (MONTH_RE.match(month_from) and MONTH_RE.match(month_to)) or month_from > month_to:
        raise ValidationError({"month_from": "Chọn khoảng tháng hợp lệ (YYYY-MM)."})
    histories = list(EmploymentHistory.objects.filter(company=company).select_related("factory"))
    latest = _latest_by_worker(histories)
    by_id = {h.id: h for h in histories}
    code_q, name_q = norm(params.get("employee_code")), norm(params.get("worker_name"))
    status_f, factory_f = params.get("status") or "all", params.get("factory") or ""
    grouped: dict[int, dict] = {}
    for rec in EmployeeMonthlyHours.objects.filter(company=company, month__gte=month_from, month__lte=month_to):
        h = by_id.get(rec.employment_history_id)
        if h is None or not h.uid:
            continue
        if factory_f and str(h.factory_id) != str(factory_f):
            continue
        if code_q and code_q not in norm(h.employee_code):
            continue
        if name_q and name_q not in norm(h.worker_name_snapshot):
            continue
        last = latest.get(h.worker_id)
        status = "unknown" if last is None else ("working" if _working(last, today) else "left")
        if status_f in ("working", "left") and status != status_f:
            continue
        row = grouped.setdefault(h.id, {
            "history": h.id, "history_uid": h.uid, "employee_code": h.employee_code,
            "worker_name": h.worker_name_snapshot, "worker": h.worker_id, "factory": h.factory_id,
            "factory_name": h.factory.name, "status": status, "regular_hours": Decimal(0), "overtime_hours": Decimal(0),
        })
        row["regular_hours"] += rec.regular_hours
        row["overtime_hours"] += rec.overtime_hours
    metric = params.get("metric") or "both"

    def value(r):
        return r["regular_hours"] if metric == "hc" else r["overtime_hours"] if metric == "tc" else r["regular_hours"] + r["overtime_hours"]

    rows = sorted(grouped.values(), key=lambda r: (-value(r), norm(r["worker_name"]), r["history_uid"]))
    for i, r in enumerate(rows, start=1):
        r.update(rank=i, total_hours=float(r["regular_hours"] + r["overtime_hours"]),
                 regular_hours=float(r["regular_hours"]), overtime_hours=float(r["overtime_hours"]))
    return rows


def seniority_ranking(company, params, today: date) -> list[dict]:
    histories = EmploymentHistory.objects.filter(company=company).select_related("factory")
    rows = []
    for h in _latest_by_worker(histories).values():
        if not h.uid or h.recruiter_partner_id or not _working(h, today):
            continue
        joined = h.join_date.isoformat()
        if params.get("factory") and str(h.factory_id) != str(params["factory"]):
            continue
        if params.get("join_from") and joined < params["join_from"]:
            continue
        if params.get("join_to") and joined > params["join_to"]:
            continue
        rows.append({
            "history": h.id, "history_uid": h.uid, "employee_code": h.employee_code,
            "worker_name": h.worker_name_snapshot, "worker": h.worker_id, "factory": h.factory_id,
            "factory_name": h.factory.name, "join_date": joined,
            "seniority_days": h.accumulated_seniority_days + max(0, (today - h.join_date).days),
        })
    rows.sort(key=lambda r: (-r["seniority_days"], norm(r["worker_name"]), r["history_uid"]))
    for i, r in enumerate(rows, start=1):
        r["rank"] = i
    return rows


def template_bytes(company) -> bytes:
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Giờ công tháng"
    ws.append(["UID lịch sử", "Mã NV", "Họ tên", "Tên nhà máy", "Tháng", "Số giờ HC", "Số giờ TC"])
    for h in (EmploymentHistory.objects.filter(company=company).exclude(uid="").exclude(employee_code="")
              .select_related("factory").order_by("-join_date")[:3]):
        ws.append([h.uid, h.employee_code, h.worker_name_snapshot, h.factory.name, date.today().strftime("%Y-%m"), 208, 40])
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="E2E8F0")
    for col in "ABCDEFG":
        ws.column_dimensions[col].width = 18
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
