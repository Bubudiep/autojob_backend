"""Nhập Excel check công / check lương. Đọc file, khớp người, tạo đợt + từng dòng NLĐ.

Logic giống bản gốc (newJob `check-attendance.tsx`), chỉ chuyển lên server:
- Đọc sheet đầu tiên, dòng 1 là tiêu đề; tên cột so khớp không dấu, không phân biệt hoa thường.
- Khớp NLĐ theo UID; không có UID thì theo "Mã nhân viên + Nhà máy" (lấy từ lịch sử đi làm, trùng thì bỏ).
- Ngày nhận cả ô ngày của Excel, số serial (vd 46000), "dd/mm/yyyy", "yyyy-mm-dd".
- Lương: cột "HC_<hệ số>" = số giờ → tiền = lương cơ bản / 26 / 8 × hệ số × giờ;
  "PC_<tên>" = phụ cấp; "KT_<tên>" = khấu trừ.
Mỗi lần nhập là một đợt mới của tháng (số đợt tự tăng). Dòng không khớp được trả về để người dùng sửa.
"""

from __future__ import annotations

import io
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Max
from rest_framework.exceptions import ValidationError

from apps.companies.models import CompanyFile
from apps.workforce.models import EmploymentHistory, Worker

from .models import AttendanceBatch, AttendanceItem, SalaryBatch, SalaryItem

RATE_KEYS = ("r100", "r130", "r150", "r200", "r270", "r300", "r390")
MAX_ROWS = 20_000
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
EXCEL_EPOCH = date(1899, 12, 30)

UID_KEYS = ["Mã tài khoản (UID)", "uid", "UID", "userId", "user_id"]
CODE_KEYS = ["Mã nhân viên", "Mã NV", "Ma NV", "employee_code"]
FACTORY_KEYS = ["Nhà máy", "Công ty", "company", "factory"]
NAME_KEYS = ["Họ tên", "Họ và tên", "full_name"]


# ----------------------------------------------------------------------------- chuẩn hoá
def norm(value) -> str:
    text = unicodedata.normalize("NFD", str(value if value is not None else ""))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn").lower().replace("đ", "d")
    return re.sub(r"[^a-z0-9]", "", text)


def pick(row: dict, keys: list[str]):
    lookup = {norm(k): k for k in row}
    for key in keys:
        source = lookup.get(norm(key))
        if source is not None:
            return row[source]
    return ""


def text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return str(value).strip()


def parse_number(value) -> float:
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    raw = re.sub(r"[^\d,.-]", "", re.sub(r"\s", "", str(value or "")))
    if not raw:
        return 0.0
    last_comma, last_dot = raw.rfind(","), raw.rfind(".")
    if last_comma >= 0 and last_dot >= 0:
        raw = raw.replace(".", "").replace(",", ".") if last_comma > last_dot else raw.replace(",", "")
    elif last_comma >= 0:
        raw = raw.replace(",", ".")
    elif raw.count(".") > 1:
        raw = raw.replace(".", "")
    elif re.fullmatch(r"\d{1,3}\.\d{3}", raw):
        raw = raw.replace(".", "")
    try:
        return float(raw)
    except ValueError:
        return 0.0


def clean_number(value: float):
    return int(value) if float(value).is_integer() else round(value, 4)


def parse_date(value) -> str:
    """Trả về 'YYYY-MM-DD' hoặc ''. Nhận datetime, số serial Excel, dd/mm/yyyy, yyyy-mm-dd."""
    if value in (None, ""):
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 1 <= value < 2_958_466:  # tới năm 9999
            return (EXCEL_EPOCH + timedelta(days=int(value))).isoformat()
        return ""
    raw = str(value).strip()
    if re.fullmatch(r"\d+(\.\d+)?", raw):
        return parse_date(float(raw))
    if m := re.match(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", raw):
        y, mo, d = map(int, m.groups())
    elif m := re.match(r"^(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})", raw):
        d, mo, y = map(int, m.groups())
    else:
        return ""
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return ""


def parse_shift(value) -> str:
    t = norm(value)
    return "night" if "dem" in t or "night" in t else "day"


def parse_bool(value) -> bool:
    return norm(value) in {"1", "x", "yes", "true", "le", "holiday", "co"}


def format_rate(label: str) -> str:
    raw = str(label).strip()
    if not raw or "%" in raw:
        return raw
    n = parse_number(raw)
    if not n:
        return raw
    pct = n * 100 if n <= 10 else n
    return f"{clean_number(round(pct, 2))}%"


def rate_number(rate: str) -> float:
    m = re.search(r"-?\d+(?:[.,]\d+)?", rate.replace(" ", ""))
    return float(m.group(0).replace(",", ".")) if m else 0.0


def strip_prefix(key: str, prefix: str):
    m = re.match(rf"^{prefix}[_\s-]+(.+)$", str(key).strip(), re.IGNORECASE)
    return m.group(1).strip() if m else None


# ----------------------------------------------------------------------------- đọc file
def read_rows(upload) -> list[dict]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover
        raise ValidationError({"file": "Máy chủ chưa cài openpyxl."}) from exc
    name = (getattr(upload, "name", "") or "").lower()
    if not name.endswith((".xlsx", ".xlsm")):
        raise ValidationError({"file": "Chỉ nhận file Excel .xlsx."})
    try:
        upload.seek(0)
        wb = load_workbook(io.BytesIO(upload.read()), read_only=True, data_only=True)
    except Exception as exc:  # file hỏng / không phải Excel
        raise ValidationError({"file": "Không đọc được file Excel."}) from exc
    try:
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        header = next(it, None)
        if not header:
            return []
        keys = [text(h) for h in header]
        rows = []
        for values in it:
            if values is None or all(v in (None, "") for v in values):
                continue
            rows.append({k: v for k, v in zip(keys, values, strict=False) if k})
            if len(rows) > MAX_ROWS:
                raise ValidationError({"file": f"File quá lớn (tối đa {MAX_ROWS:,} dòng)."})
        return rows
    finally:
        wb.close()


def parse_attendance(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows:
        rates = {k: parse_number(pick(row, [f"{k[1:]}%", k[1:], k])) for k in RATE_KEYS}
        item = {
            "uid": text(pick(row, UID_KEYS)),
            "employee_code": text(pick(row, CODE_KEYS)),
            "factory": text(pick(row, FACTORY_KEYS)),
            "full_name": text(pick(row, NAME_KEYS)),
            "rates": {k: clean_number(v) for k, v in rates.items()},
            "date": parse_date(pick(row, ["Ngày", "date", "Ngày công"])),
            "shift": parse_shift(pick(row, ["Ca", "shift"])),
            "is_holiday": parse_bool(pick(row, ["Lễ", "Ngày lễ", "is_holiday", "holiday"])),
            "hc_hours": clean_number(parse_number(pick(row, ["Giờ HC", "HC", "hc_hours", "Giờ hành chính"]))),
            "ot_hours": clean_number(parse_number(pick(row, ["Giờ TC", "TC", "ot_hours", "Giờ tăng ca"]))),
        }
        has_rates = any(v > 0 for v in rates.values())
        if (item["uid"] or (item["employee_code"] and item["factory"])) and (item["date"] or has_rates):
            out.append(item)
    return out


def parse_salary(rows: list[dict]) -> list[dict]:
    out = []
    for row in rows:
        base = parse_number(pick(row, ["Lương cơ bản", "Luong co ban", "base_salary"]))
        unit = base / 26 / 8
        wage, allowance, deduction = [], [], []
        for key, value in row.items():
            if (label := strip_prefix(key, "HC")) is not None:
                hours = parse_number(value)
                if hours > 0:
                    rate = format_rate(label)
                    wage.append({"rate": rate, "hours": clean_number(hours),
                                 "amount": round(unit * rate_number(rate) / 100 * hours)})
            elif (label := strip_prefix(key, "PC")) is not None:
                if (amount := parse_number(value)) > 0:
                    allowance.append({"label": label, "amount": clean_number(amount)})
            elif (label := strip_prefix(key, "KT")) is not None:
                if (amount := parse_number(value)) > 0:
                    deduction.append({"label": label, "amount": clean_number(amount)})
        code, factory = text(pick(row, CODE_KEYS)), text(pick(row, FACTORY_KEYS))
        item = {
            "uid": text(pick(row, UID_KEYS)),
            "employee_code": code,
            "factory": factory,
            "personal": {
                "employee_code": code,
                "company": factory,
                "full_name": text(pick(row, NAME_KEYS)),
                "start_date": parse_date(pick(row, ["Ngày vào làm", "Ngay vao lam", "start_date"])),
                "end_date": parse_date(pick(row, ["Ngày nghỉ", "Ngay nghi", "end_date"])),
                "base_salary": clean_number(base),
                "standard_workdays": clean_number(parse_number(pick(row, ["Số công HC", "So cong HC", "standard_workdays"]))),
            },
            "wage_lines": wage,
            "allowance_lines": allowance,
            "deduction_lines": deduction,
        }
        if (item["uid"] or (code and factory)) and (wage or allowance or deduction):
            out.append(item)
    return out


def salary_totals(item: dict) -> dict:
    wage = sum(line["amount"] for line in item["wage_lines"])
    allowance = sum(line["amount"] for line in item["allowance_lines"])
    deduction = sum(line["amount"] for line in item["deduction_lines"])
    return {"wage": wage, "allowance": allowance, "deduction": deduction, "net": wage + allowance - deduction}


# ----------------------------------------------------------------------------- khớp người
class Matcher:
    def __init__(self, company):
        workers = list(Worker.objects.filter(company=company).only("id", "uid", "full_name"))
        self.by_id = {w.id: w for w in workers}
        self.by_uid = {w.uid.strip().lower(): w for w in workers if w.uid}
        self.by_code: dict[str, Worker | None] = {}
        histories = EmploymentHistory.objects.filter(company=company).exclude(employee_code="") \
            .values_list("worker_id", "employee_code", "factory__name")
        for worker_id, code, factory in histories:
            key = self.key(code, factory)
            w = self.by_id.get(worker_id)
            if not key or w is None:
                continue
            prev = self.by_code.get(key, w)
            self.by_code[key] = w if (key not in self.by_code or prev is w) else None  # trùng → không đoán

    @staticmethod
    def key(code, factory) -> str:
        c, f = norm(code), norm(factory)
        return f"{c}::{f}" if c and f else ""

    def find(self, item: dict) -> Worker | None:
        if item["uid"]:
            return self.by_uid.get(item["uid"].lower())
        return self.by_code.get(self.key(item["employee_code"], item["factory"]))


def _unmatched(item: dict, extra: dict) -> dict:
    return {"reason": "Không khớp được nhân sự theo UID hoặc mã nhân viên + nhà máy", "uid": item["uid"],
            "employee_code": item["employee_code"], "factory": item["factory"], **extra}


# ----------------------------------------------------------------------------- tạo đợt
@dataclass
class ImportResult:
    batch: object | None
    total_rows: int
    matched_workers: int
    unmatched: list[dict] = field(default_factory=list)


def _check_month(month: str) -> str:
    month = (month or "").strip()
    if not MONTH_RE.match(month):
        raise ValidationError({"month": "Tháng phải có dạng YYYY-MM."})
    return month


def _save_source(request, upload, category: str) -> CompanyFile:
    company = request.company
    limit = company.max_storage_bytes
    if limit is not None and company.storage_used_bytes() + upload.size > limit:
        raise ValidationError({"file": "Công ty đã dùng hết dung lượng của gói dịch vụ."})
    upload.seek(0)
    return CompanyFile.objects.create(
        company=company, category=category, file=ContentFile(upload.read(), name=upload.name),
        original_name=upload.name, size=upload.size,
        content_type=getattr(upload, "content_type", "") or "", uploaded_by=request.user,
    )


def _next_round(model, company, month: str) -> int:
    return (model.objects.filter(company=company, month=month).aggregate(m=Max("round_no"))["m"] or 0) + 1


def import_attendance(request, upload, month: str, note: str = "") -> ImportResult:
    month = _check_month(month)
    parsed = parse_attendance(read_rows(upload))
    if not parsed:
        raise ValidationError({"file": "File không có dòng công hợp lệ (cần UID hoặc Mã nhân viên + Nhà máy, và Ngày)."})
    matcher = Matcher(request.company)
    grouped: dict[int, dict] = {}
    unmatched = []
    for item in parsed:
        worker = matcher.find(item)
        if worker is None:
            unmatched.append(_unmatched(item, {"date": item["date"]}))
            continue
        g = grouped.setdefault(worker.id, {"worker": worker, "rows": [], "summary": dict.fromkeys(RATE_KEYS, 0)})
        if not any(g["summary"].values()) and any(item["rates"].values()):
            g["summary"] = item["rates"]
        if item["date"]:
            g["rows"].append({k: item[k] for k in ("date", "shift", "is_holiday", "hc_hours", "ot_hours")})
    if not grouped:
        return ImportResult(None, len(parsed), 0, unmatched)

    with transaction.atomic():
        round_no = _next_round(AttendanceBatch, request.company, month)
        batch = AttendanceBatch.objects.create(
            company=request.company, month=month, round_no=round_no, note=note, total_users=len(grouped),
            total_rows=len(parsed), source_file=_save_source(request, upload, "imports"))
        AttendanceItem.objects.bulk_create([
            AttendanceItem(company=request.company, batch=batch, worker=g["worker"], month=month, round_no=round_no,
                           rows=sorted(g["rows"], key=lambda r: r["date"]), summary=g["summary"])
            for g in grouped.values()
        ])
    return ImportResult(batch, len(parsed), len(grouped), unmatched)


def import_salary(request, upload, month: str, note: str = "") -> ImportResult:
    month = _check_month(month)
    parsed = parse_salary(read_rows(upload))
    if not parsed:
        raise ValidationError({"file": "File không có dòng lương hợp lệ (cần UID hoặc Mã nhân viên + Nhà máy, và cột HC_ / PC_ / KT_)."})
    matcher = Matcher(request.company)
    grouped: dict[int, dict] = {}
    unmatched = []
    for item in parsed:
        worker = matcher.find(item)
        if worker is None:
            unmatched.append(_unmatched(item, {"start_date": item["personal"]["start_date"],
                                               "end_date": item["personal"]["end_date"]}))
            continue
        g = grouped.get(worker.id)
        if g is None:
            grouped[worker.id] = {"worker": worker, "personal": dict(item["personal"]), "wage_lines": [],
                                  "allowance_lines": [], "deduction_lines": []}
            g = grouped[worker.id]
        else:
            for k, v in item["personal"].items():
                if not g["personal"].get(k):
                    g["personal"][k] = v
        for k in ("wage_lines", "allowance_lines", "deduction_lines"):
            g[k].extend(item[k])
    if not grouped:
        return ImportResult(None, len(parsed), 0, unmatched)

    with transaction.atomic():
        round_no = _next_round(SalaryBatch, request.company, month)
        batch = SalaryBatch.objects.create(
            company=request.company, month=month, round_no=round_no, note=note, total_users=len(grouped),
            total_rows=len(parsed), source_file=_save_source(request, upload, "imports"))
        SalaryItem.objects.bulk_create([
            SalaryItem(company=request.company, batch=batch, worker=g["worker"], month=month, round_no=round_no,
                       personal=g["personal"], wage_lines=g["wage_lines"], allowance_lines=g["allowance_lines"],
                       deduction_lines=g["deduction_lines"], totals=salary_totals(g))
            for g in grouped.values()
        ])
    return ImportResult(batch, len(parsed), len(grouped), unmatched)


# ----------------------------------------------------------------------------- file mẫu
def template_workbook(kind: str, company, month: str) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill

    sample = (EmploymentHistory.objects.filter(company=company).exclude(employee_code="")
              .select_related("worker", "factory").order_by("-join_date").first())
    uid = (sample.worker.uid if sample else "") or "HL000000"
    code = sample.employee_code if sample else "NV001"
    factory = sample.factory.name if sample else "Nhà máy A"
    name = (sample.worker.full_name if sample else "") or "Nguyễn Văn A"
    y, m = (int(x) for x in month.split("-"))

    def d(day):
        return date(y, m, day)

    wb = Workbook()
    ws = wb.active
    if kind == "attendance":
        ws.title = "Bảng kiểm công"
        header = ["Mã tài khoản (UID)", "Mã nhân viên", "Nhà máy", "Họ tên", "Ngày", "Ca", "Lễ",
                  "Giờ hành chính", "Giờ tăng ca", "100%", "130%", "150%", "200%", "270%", "300%", "390%"]
        rows = [
            [uid, code, factory, name, d(1), "Ngày", "", 8, 2, 10, 6, 2, 0, 0, 8, 0],
            [uid, code, factory, name, d(2), "Đêm", "", 8, 1],
            [uid, code, factory, name, d(3), "Ngày", "x", 8, 0],
        ]
    else:
        ws.title = "Bảng kiểm lương"
        header = ["Mã tài khoản (UID)", "Mã nhân viên", "Nhà máy", "Họ tên", "Ngày vào làm", "Ngày nghỉ",
                  "Lương cơ bản", "Số công HC", "HC_100%", "HC_130%", "HC_150%", "HC_200%", "HC_270%", "HC_300%",
                  "HC_390%", "PC_Đời sống", "PC_Chuyên cần", "KT_BHXH", "KT_Ứng"]
        rows = [[uid, code, factory, name, d(1), None, 5_000_000, 26, 208, 12, 10, None, None, None, None,
                 300_000, 500_000, 525_000, 200_000]]
    ws.append(header)
    for r in rows:
        ws.append(r)
    for cell in ws[1]:
        cell.font = Font(bold=True)
        cell.fill = PatternFill("solid", fgColor="E2E8F0")
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = max(12, len(str(col[0].value)) + 4)
    for row in ws.iter_rows(min_row=2):
        for cell in row:
            if isinstance(cell.value, date):
                cell.number_format = "dd/mm/yyyy"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
