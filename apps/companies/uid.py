"""Cấp mã UID theo công ty (AJ-106) — giống `uid-counter-server.ts` của bản gốc.

- NLĐ:          <prefix><6 số>          vd HL000018
- Lịch sử đi làm: <prefix><YYMM><4 số>  vd HL26080005 (YYMM = tháng vào làm)
prefix = CompanySettings.account_code_prefix (trống → mã công ty viết hoa).
Bộ đếm lưu ở UidCounter, khoá dòng khi cấp; luôn lấy max(bộ đếm, mã lớn nhất đang có) để không trùng
khi có người nhập tay hoặc import.
"""

import re
from datetime import date

from django.db import transaction
from django.utils import timezone

from .models import CompanySettings, UidCounter


def company_prefix(company) -> str:
    settings = CompanySettings.objects.filter(company=company).first()
    return normalize_prefix(company, settings.account_code_prefix if settings else "")


def normalize_prefix(company, value: str) -> str:
    prefix = (value or "").strip() or company.code
    return re.sub(r"[^A-Z0-9]", "", prefix.upper()) or "TEMP"


def plan_worker_prefix(company, new_value: str) -> list:
    """NLĐ cần đổi UID nếu dùng tiền tố `new_value`: [(worker, uid mới)], chưa ghi gì.

    Chỉ đụng mã do hệ thống cấp (<tiền tố từng dùng><6 số>); mã nhập tay / import kiểu khác giữ nguyên.
    Giữ nguyên phần số; số đã có người dùng ở tiền tố mới thì cấp số tiếp theo.
    """
    from apps.workforce.models import Worker

    new = normalize_prefix(company, new_value)
    known = {company_prefix(company), normalize_prefix(company, "")}
    known.update(UidCounter.objects.filter(company=company, counter_type=UidCounter.CounterType.USER)
                 .exclude(prefix="").values_list("prefix", flat=True))
    known.discard(new)
    if not known:
        return []
    old_pattern = re.compile(rf"^(?:{'|'.join(re.escape(p) for p in sorted(known))})(\d{{6}})$")
    new_pattern = re.compile(rf"^{re.escape(new)}(\d{{6}})$")

    todo, used = [], set()
    for w in Worker.objects.filter(company=company).exclude(uid="").only("id", "uid", "company_id", "user_id").order_by("uid", "id"):
        uid = w.uid.strip().upper()
        if m := new_pattern.match(uid):
            used.add(int(m.group(1)))
        elif m := old_pattern.match(uid):
            todo.append((w, int(m.group(1))))

    counter = UidCounter.objects.filter(company=company, counter_key=f"{company.pk}:user:{new}").first()
    last = max([counter.current_value if counter else 0, *used, *(n for _, n in todo)])
    out = []
    for w, number in todo:
        if number in used:
            last += 1
            number = last
            if number >= 10 ** 6:
                raise ValueError(f"Hết mã UID cho tiền tố {new}")
        used.add(number)
        out.append((w, f"{new}{number:06d}"))
    return out


def _scan_max(qs, pattern: re.Pattern) -> int:
    best = 0
    for uid in qs.values_list("uid", flat=True):
        m = pattern.match((uid or "").strip().upper())
        if m:
            best = max(best, int(m.group(1)))
    return best


def allocate(company, kind: str, reference: date | None = None) -> str:
    """kind = "user" (NLĐ) | "employment_history"."""
    from apps.workforce.models import EmploymentHistory, Worker

    prefix = company_prefix(company)
    if kind == "user":
        key, period, width = f"{company.pk}:user:{prefix}", "", 6
        pattern = re.compile(rf"^{re.escape(prefix)}(\d{{6}})$")
        qs = Worker.objects.filter(company=company, uid__startswith=prefix)
        counter_type = UidCounter.CounterType.USER
    else:
        ref = reference or timezone.localdate()
        period = f"{ref.year}{ref.month:02d}"
        key, width = f"{company.pk}:employment_history:{prefix}:{period}", 4
        pattern = re.compile(rf"^{re.escape(prefix)}{period[2:]}(\d{{4}})$")
        qs = EmploymentHistory.objects.filter(company=company, uid__startswith=f"{prefix}{period[2:]}")
        counter_type = UidCounter.CounterType.EMPLOYMENT_HISTORY

    with transaction.atomic():
        counter, _ = UidCounter.objects.select_for_update().get_or_create(
            company=company, counter_key=key,
            defaults={"counter_type": counter_type, "prefix": prefix, "period": period},
        )
        value = max(counter.current_value, _scan_max(qs, pattern)) + 1
        if value >= 10 ** width:
            raise ValueError(f"Hết mã UID cho {key}")
        counter.current_value = value
        counter.save(update_fields=["current_value", "updated_at"])
    return f"{prefix}{period[2:]}{value:0{width}d}"
