"""Tìm ngày công cuối từ bảng công Excel của nhà máy (AJ-207) — chuyển từ `lib/last-working-day.ts` của bản gốc.

Ba kiểu bảng:
- vertical:            mỗi dòng 1 ngày — cột Mã NV, cột Ngày, cột Số giờ.
- horizontal-single:   mỗi dòng 1 người — các cột ngày nằm ngang (tiêu đề là ngày), ô là số giờ.
- horizontal-multi:    như trên nhưng 1 người nhiều dòng (dòng sau để trống Mã NV = cùng người dòng trên).
Ngày công cuối = ngày muộn nhất có số giờ > 0. Không lưu gì vào CSDL.
"""

from __future__ import annotations

import io
import re
from datetime import date, datetime, timedelta

from rest_framework.exceptions import ValidationError

from .excel_import import EXCEL_EPOCH

LAYOUTS = ("vertical", "horizontal-single", "horizontal-multi")
PREVIEW_ROWS = 20
MAX_ROWS = 50_000


def _workbook(upload):
    from openpyxl import load_workbook

    name = (getattr(upload, "name", "") or "").lower()
    if not name.endswith((".xlsx", ".xlsm")):
        raise ValidationError({"file": "Chỉ nhận file Excel .xlsx."})
    try:
        upload.seek(0)
        return load_workbook(io.BytesIO(upload.read()), read_only=True, data_only=True)
    except Exception as exc:
        raise ValidationError({"file": "Không đọc được file Excel."}) from exc


def _rows(wb, sheet: str) -> list[list]:
    if sheet not in wb.sheetnames:
        raise ValidationError({"sheet": "Không có sheet này trong file."})
    rows = []
    for values in wb[sheet].iter_rows(values_only=True):
        rows.append(list(values))
        if len(rows) > MAX_ROWS:
            raise ValidationError({"file": f"Sheet quá lớn (tối đa {MAX_ROWS:,} dòng)."})
    return rows


def _cell(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def inspect(upload, sheet: str | None) -> dict:
    wb = _workbook(upload)
    try:
        sheet = sheet or wb.sheetnames[0]
        rows = _rows(wb, sheet)
        return {"sheets": wb.sheetnames, "sheet": sheet, "total_rows": len(rows),
                "preview": [[_cell(v) for v in r] for r in rows[:PREVIEW_ROWS]]}
    finally:
        wb.close()


def parse_hours(value) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return float(value)
    raw = re.sub(r"\s", "", str(value or "")).replace(",", ".")
    if not raw or not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", raw):
        return None
    return float(raw)


def parse_date(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, int | float) and not isinstance(value, bool):
        try:
            return EXCEL_EPOCH + timedelta(days=int(value))
        except OverflowError:
            return None
    text = str(value or "").strip()
    try:
        if m := re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", text):
            return date(int(m[3]), int(m[2]), int(m[1]))
        if m := re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[T\s].*)?$", text):
            return date(int(m[1]), int(m[2]), int(m[3]))
    except ValueError:
        return None
    return None


def _code(value) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value if value is not None else "").strip()


def _col(row: list, idx: int | None):
    return row[idx] if idx is not None and 0 <= idx < len(row) else None


def process(upload, sheet: str, layout: str, mapping: dict) -> list[dict]:
    if layout not in LAYOUTS:
        raise ValidationError({"layout": "Kiểu bảng không hợp lệ."})

    def idx(name, required=False):
        v = mapping.get(name)
        if v in (None, ""):
            if required:
                raise ValidationError({name: "Chưa chọn cột."})
            return None
        try:
            return int(v)
        except (TypeError, ValueError) as exc:
            raise ValidationError({name: "Cột không hợp lệ."}) from exc

    header_row = idx("header_row", True)
    code_col = idx("employee_code_column", True)
    name_col = idx("employee_name_column")
    wb = _workbook(upload)
    try:
        rows = _rows(wb, sheet)
    finally:
        wb.close()
    header = rows[header_row] if header_row < len(rows) else []

    date_cols: list[int] = []
    if layout == "vertical":
        date_col, hours_col = idx("date_column", True), idx("hours_column", True)
    else:
        start, end = idx("date_start_column", True), idx("date_end_column", True)
        if end < start:
            raise ValidationError({"date_end_column": "Cột ngày kết thúc không thể đứng trước cột ngày bắt đầu."})
        date_cols = [c for c in range(start, end + 1) if parse_date(_col(header, c))]
        if not date_cols:
            raise ValidationError({"date_start_column": "Khoảng cột đã chọn không có ngày hợp lệ trên dòng tiêu đề."})

    results: dict[str, dict] = {}
    active = ""
    for row in rows[header_row + 1:]:
        code = _code(_col(row, code_col))
        if layout == "horizontal-multi":
            if code:
                active = code
            else:
                code = active
        if not code:
            continue
        name = str(_col(row, name_col) or "").strip() if name_col is not None else ""
        res = results.setdefault(code, {"employee_code": code, "employee_name": name, "last_working_day": None})
        if not res["employee_name"] and name:
            res["employee_name"] = name

        if layout == "vertical":
            hours = parse_hours(_col(row, hours_col))
            worked = [parse_date(_col(row, date_col))] if hours is not None and hours > 0 else []
        else:
            worked = [parse_date(_col(header, c)) for c in date_cols if (parse_hours(_col(row, c)) or 0) > 0]
        for day in worked:
            if day and (res["last_working_day"] is None or day > res["last_working_day"]):
                res["last_working_day"] = day
    if not results:
        raise ValidationError({"employee_code_column": "Không tìm thấy Mã NV hợp lệ trong sheet đã chọn."})
    out = list(results.values())
    for r in out:
        r["last_working_day"] = r["last_working_day"].isoformat() if r["last_working_day"] else None
    return out


def export_bytes(results: list[dict]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font

    wb = Workbook()
    ws = wb.active
    ws.title = "Ngày công cuối"
    ws.append(["Mã NV", "Họ tên", "Ngày công cuối"])
    for r in results:
        ws.append([r["employee_code"], r["employee_name"],
                   date.fromisoformat(r["last_working_day"]) if r["last_working_day"] else None])
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for row in ws.iter_rows(min_row=2, min_col=3, max_col=3):
        row[0].number_format = "dd/mm/yyyy"
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width, ws.column_dimensions["C"].width = 16, 30, 18
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
