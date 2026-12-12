"""Xuất Excel lịch sử đi làm (AJ-503) — chuyển từ `lib/staff-export-server.ts` bản gốc.

Lọc: nhà máy đã chọn, trạng thái (all / working / left), chỉ lấy NLĐ có lần đi làm cuối còn làm hoặc nghỉ
từ `history_from` trở đi. Staff: chỉ nhà máy đang quản lý hoặc lịch sử do mình tuyển (như bản gốc).
Hai mẫu: basic (cơ bản) và full (thêm UID, ngân hàng, tài khoản). File cũng được lưu vào Tài liệu / exports.
"""

from __future__ import annotations

import io
from datetime import date

from django.db.models import Q

MODES = ("basic", "full")
STATUSES = ("all", "working", "left")


def _d(value) -> str:
    return value.strftime("%d/%m/%Y") if value else ""


def _working(h, today: date) -> bool:
    return h.leave_date is None or h.leave_date > today


def _recruiter(h) -> tuple[str, str]:
    if h.recruiter_staff_id:
        return h.recruiter_staff.full_name or h.recruiter_staff.username, "Nội bộ"
    if h.recruiter_partner_id:
        return h.recruiter_partner.name, "Đối tác"
    return "", ""


def query(company, user, role: str, factory_ids: list[int], status: str, today: date):
    from .models import EmploymentHistory
    from .scope import managed_factory_ids

    qs = EmploymentHistory.objects.filter(company=company, factory_id__in=factory_ids)
    if role == "staff":
        qs = qs.filter(Q(factory_id__in=managed_factory_ids(company, user, today)) | Q(recruiter_staff=user))
    if status == "working":
        qs = qs.filter(Q(leave_date__isnull=True) | Q(leave_date__gt=today))
    elif status == "left":
        qs = qs.filter(leave_date__isnull=False, leave_date__lte=today)
    return qs.select_related("worker", "worker__user", "factory", "main_house", "recruiter_staff", "recruiter_partner")


def latest_info(company, worker_ids) -> dict[int, tuple[bool, date | None]]:
    """NLĐ → (lần đi làm cuối còn làm?, ngày nghỉ của lần đó) — xét mọi nhà máy, không chỉ nhà máy đã chọn."""
    from .models import EmploymentHistory

    info: dict[int, tuple[bool, date | None]] = {}
    today = date.today()
    rows = (EmploymentHistory.objects.filter(company=company, worker_id__in=worker_ids)
            .order_by("worker_id", "-join_date", "-created_at").values("worker_id", "leave_date"))
    for r in rows:
        if r["worker_id"] not in info:
            leave = r["leave_date"]
            info[r["worker_id"]] = (leave is None or leave > today, leave)
    return info


def build_rows(histories, info, mode: str, today: date) -> list[dict]:
    histories = sorted(histories, key=lambda h: (-(h.join_date.toordinal()),
                                                 h.worker_date_of_birth_snapshot or date.max,
                                                 (h.worker_name_snapshot or "").lower()))
    rows = []
    for i, h in enumerate(histories, 1):
        w = h.worker
        name, kind = _recruiter(h)
        working, last_leave = info.get(h.worker_id, (None, None))
        latest = "" if working is None else ("Đang làm" if working else "Đã nghỉ")
        common = {
            "Mã lịch sử": h.uid,
            "Mã nhân viên": h.employee_code,
            "Họ tên tại thời điểm đi làm": h.worker_name_snapshot,
            "CCCD tại thời điểm đi làm": h.worker_cccd_snapshot,
            "Ngày sinh tại thời điểm đi làm": _d(h.worker_date_of_birth_snapshot),
            "Địa chỉ thường trú tại thời điểm đi làm": h.worker_address_snapshot or h.hometown_snapshot,
            "Ngày cấp CCCD tại thời điểm đi làm": _d(h.cccd_issue_date),
            "Mã số thuế": h.worker_tax_code_snapshot,
            "Người tuyển": name,
            "Loại người tuyển": kind,
            "Nhà máy": h.factory.name if h.factory_id else "",
            "Nhà chính": h.main_house.name if h.main_house_id else "",
            "Ngày vào": _d(h.join_date),
            "Ngày nghỉ": _d(h.leave_date),
            "Trạng thái": "Đang làm" if _working(h, today) else "Đã nghỉ",
            "Trạng thái làm việc": latest,
            "Ngày nghỉ cuối cùng": _d(last_leave),
            "Thâm niên tích luỹ (ngày)": h.accumulated_seniority_days or 0,
            "Số điện thoại": w.phone,
            "Giới tính": w.gender,
        }
        if mode == "basic":
            rows.append({"STT": i, **common, "Tài khoản gốc": w.full_name})
        else:
            user = w.user
            rows.append({
                "STT": i, "Mã tài khoản (UID)": w.uid, **common, "Ghi chú": h.note,
                "Ngân hàng": w.bank_name, "Số tài khoản": w.bank_account_number, "Tên chủ tài khoản": w.bank_account_name,
                "Ghi chú STK": w.bank_account_note, "Tên đăng nhập": user.username if user else "",
                "Trạng thái tài khoản": ("Hoạt động" if user.is_active else "Khoá") if user else "",
            })
    return rows


def workbook_bytes(rows: list[dict], mode: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Lao động cơ bản" if mode == "basic" else "Lao động đầy đủ"
    headers = list(rows[0].keys())
    ws.append(headers)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for r in rows:
        ws.append([r[h] for h in headers])
    for i, h in enumerate(headers, 1):
        width = max([len(str(h))] + [len(str(r[h] or "")) for r in rows[:200]])
        ws.column_dimensions[get_column_letter(i)].width = min(max(width + 2, 8), 50)
    ws.freeze_panes = "B2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export(company, user, role: str, factory_ids: list[int], status: str, history_from: date, mode: str,
           today: date | None = None) -> list[dict]:
    today = today or date.today()
    histories = list(query(company, user, role, factory_ids, status, today))
    info = latest_info(company, {h.worker_id for h in histories})
    eligible = {wid for wid, (_, leave) in info.items() if leave is None or leave >= history_from}
    return build_rows([h for h in histories if h.worker_id in eligible], info, mode, today)
