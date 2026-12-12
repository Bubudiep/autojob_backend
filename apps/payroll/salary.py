"""Tính lương ước tính từ chấm công tự ghi (AJ-306) — chuyển từ `lib/salary.ts` + `lib/payroll-cycle.ts` bản gốc.

Hệ số: 100, 130, 150, 200, 270, 300, 390 (%). Lương giờ = LCB / số giờ chuẩn (208 = 26 ngày × 8h).
Kỳ công: không có ngày chốt → cả tháng; có ngày chốt N → (N+1 tháng trước) … N tháng này.
Ngày chốt lấy theo NLĐ, không có thì theo nhà máy đang làm (giống bản gốc tìm nhà máy theo tên công ty).
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

RATES = (100, 130, 150, 200, 270, 300, 390)
STANDARD_HOURS = 208
DOI_SONG_DAYS = 26


def empty_buckets() -> dict[int, float]:
    return dict.fromkeys(RATES, 0.0)


def _add(b: dict[int, float], rate: int, h: float) -> None:
    if h > 0:
        b[rate] += h


def _split_night(total: float, low: int, high: int, b: dict[int, float]) -> None:
    """Ca đêm ngày CN / lễ: 2h đầu hệ số thấp, 7h tiếp hệ số cao, còn lại hệ số thấp."""
    h1 = min(total, 2)
    h2 = min(max(total - 2, 0), 7)
    h3 = max(total - 9, 0)
    _add(b, low, h1 + h3)
    _add(b, high, h2)


def distribute_day(day: date, shift: str, is_holiday: bool, hc: float, ot: float, b: dict[int, float]) -> None:
    hc, ot = max(0.0, float(hc or 0)), max(0.0, float(ot or 0))
    night = shift == "night"
    if is_holiday:
        if night:
            _split_night(hc + ot, 300, 390, b)
        else:
            _add(b, 300, hc + ot)
    elif day.weekday() == 6:  # Chủ nhật
        if night:
            _split_night(hc + ot, 200, 270, b)
        else:
            _add(b, 200, hc + ot)
    elif night:
        # HC đêm: 2h đầu 100%, 6h tiếp 130%, còn lại 100%; OT đêm: 1h đầu 200%, còn lại 150%
        _add(b, 100, min(hc, 2) + max(hc - 8, 0))
        _add(b, 130, min(max(hc - 2, 0), 6))
        _add(b, 200, min(ot, 1))
        _add(b, 150, max(ot - 1, 0))
    else:
        _add(b, 100, hc)
        _add(b, 150, ot)


@dataclass
class Period:
    start: date
    end: date
    cutoff_day: int | None

    @property
    def title(self) -> str:
        if self.cutoff_day is None:
            return f"Tháng {self.end.month:02d}/{self.end.year}"
        return f"Kỳ công {self.start:%d/%m} - {self.end:%d/%m}"


def normalize_cutoff(value) -> int | None:
    try:
        day = int(value)
    except (TypeError, ValueError):
        return None
    return day if 1 <= day <= 31 else None


def payroll_period(year: int, month: int, cutoff_day=None) -> Period:
    cutoff = normalize_cutoff(cutoff_day)
    last = calendar.monthrange(year, month)[1]
    if cutoff is None:
        return Period(date(year, month, 1), date(year, month, last), None)
    py, pm = (year - 1, 12) if month == 1 else (year, month - 1)
    prev_end = date(py, pm, min(cutoff, calendar.monthrange(py, pm)[1]))
    return Period(prev_end + timedelta(days=1), date(year, month, min(cutoff, last)), cutoff)


def _num(value: Decimal | float | None) -> float:
    return float(value or 0)


def calc_salary(rows, worker, period: Period, today: date | None = None) -> dict:
    """rows: AttendanceRecord trong kỳ. Trả về giờ theo hệ số + tiền (làm tròn đồng)."""
    b = empty_buckets()
    for r in rows:
        distribute_day(r.date, r.shift, r.is_holiday, _num(r.hc_hours), _num(r.ot_hours), b)
    lcb = _num(worker.lcb)
    hourly = lcb / STANDARD_HOURS if lcb else 0.0
    wage = sum(hourly * rate / 100 * h for rate, h in b.items())

    # Chuyên cần: đủ công mọi ngày trừ CN từ đầu kỳ tới hôm nay (bản gốc tính tới hôm nay; ở đây chặn ở cuối kỳ
    # để xem lại kỳ cũ vẫn đúng). Đời sống: chia 26, nhân số ngày công không phải CN / lễ.
    today = today or date.today()
    end = max(period.start, min(today, period.end))
    attended = {r.date for r in rows}
    full = all(d in attended for d in _days(period.start, end) if d.weekday() != 6)
    chuyen_can = _num(worker.chuyen_can) if full else 0.0
    eligible = sum(1 for r in rows if r.date.weekday() != 6 and not r.is_holiday)
    doi_song = _num(worker.doi_song) / DOI_SONG_DAYS * eligible
    tham_nien = _num(worker.tham_nien)
    allowance = chuyen_can + doi_song + tham_nien
    return {
        "buckets": [{"rate": rate, "hours": round(h, 2), "amount": round(hourly * rate / 100 * h)} for rate, h in b.items()],
        "hourly": round(hourly, 2),
        "wage": round(wage),
        "chuyen_can": round(chuyen_can),
        "full_attendance": full,
        "doi_song": round(doi_song),
        "doi_song_days": eligible,
        "tham_nien": round(tham_nien),
        "allowance": round(allowance),
        "total": round(wage + allowance),
        "days": len(attended),
        "hc_hours": round(sum(_num(r.hc_hours) for r in rows), 2),
        "ot_hours": round(sum(_num(r.ot_hours) for r in rows), 2),
    }


def _days(start: date, end: date):
    d = start
    while d <= end:
        yield d
        d += timedelta(days=1)


def worker_cutoff(worker) -> int | None:
    cutoff = normalize_cutoff(worker.attendance_cutoff_day)
    if cutoff is not None:
        return cutoff
    history = (worker.employment_histories.filter(status="working").select_related("factory")
               .order_by("-join_date").first())
    return normalize_cutoff(history.factory.attendance_cutoff_day) if history and history.factory else None


def estimate(worker, year: int, month: int, today: date | None = None) -> dict:
    from .models import AttendanceRecord

    period = payroll_period(year, month, worker_cutoff(worker))
    rows = list(AttendanceRecord.objects.filter(company=worker.company, worker=worker,
                                                date__range=(period.start, period.end)))
    return {
        "worker": worker.pk,
        "worker_name": worker.full_name,
        "period": {"start": period.start, "end": period.end, "title": period.title, "cutoff_day": period.cutoff_day},
        "lcb": round(_num(worker.lcb)),
        **calc_salary(rows, worker, period, today),
    }
