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
    prefix = (settings.account_code_prefix if settings else "") or company.code
    return re.sub(r"[^A-Z0-9]", "", prefix.upper()) or "TEMP"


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
