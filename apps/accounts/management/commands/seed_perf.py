"""Dữ liệu giả cỡ lớn để đo hiệu năng (chỉ chạy khi DEBUG). Tạo riêng công ty `perf`, không đụng công ty khác.

    python manage.py seed_perf --workers 60000          # tạo
    python manage.py seed_perf --delete                 # xoá công ty perf
"""

import random
from datetime import date, timedelta

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from apps.accounts.models import User
from apps.companies.models import Company
from apps.payroll.models import Advance, AttendanceRecord, EmployeeMonthlyHours
from apps.workforce.models import EmploymentHistory, Factory, FactoryManager, RecruitmentEntity, Worker

CODE = "perf"
HO = ["Nguyễn", "Trần", "Lê", "Phạm", "Hoàng", "Huỳnh", "Phan", "Vũ", "Võ", "Đặng", "Bùi", "Đỗ", "Hồ", "Ngô", "Dương"]
DEM = ["Văn", "Thị", "Hữu", "Đức", "Minh", "Ngọc", "Thanh", "Quốc", "Thu", "Hoài", "Gia", "Bảo"]
TEN = ["An", "Bình", "Cường", "Dũng", "Giang", "Hà", "Hải", "Hạnh", "Hùng", "Lan", "Linh", "Long", "Mai", "Nam",
       "Nga", "Phong", "Phương", "Quân", "Sơn", "Tâm", "Thảo", "Trang", "Tuấn", "Vy", "Yến"]
BATCH = 5000


def bulk(model, rows):
    for i in range(0, len(rows), BATCH):
        model.objects.bulk_create(rows[i:i + BATCH], batch_size=BATCH)


class Command(BaseCommand):
    help = "Tạo / xoá dữ liệu giả cỡ lớn (công ty perf) để đo hiệu năng."

    def add_arguments(self, parser):
        parser.add_argument("--workers", type=int, default=60000)
        parser.add_argument("--attendance-workers", type=int, default=8000, help="Số NLĐ có chấm công ngày (×120 ngày)")
        parser.add_argument("--delete", action="store_true")

    def handle(self, *args, workers, attendance_workers, delete, **opts):
        if not settings.DEBUG:
            raise CommandError("Chỉ chạy khi DEBUG=True (máy dev).")
        company = Company.objects.filter(code=CODE).first()
        if company:
            self.stdout.write("Xoá dữ liệu perf cũ…")
            with connection.cursor() as c:
                for model in (AttendanceRecord, EmployeeMonthlyHours, Advance, EmploymentHistory, FactoryManager,
                              Worker, Factory, RecruitmentEntity):
                    c.execute(f'DELETE FROM "{model._meta.db_table}" WHERE company_id = %s', [company.id])
            User.objects.filter(company=company).delete()
            from apps.companies.models import CompanySettings
            CompanySettings.objects.filter(company=company).delete()
            company.delete()
        if delete:
            self.stdout.write(self.style.SUCCESS("Đã xoá công ty perf."))
            return

        rnd = random.Random(42)
        today = date.today()
        with transaction.atomic():
            company = Company.objects.create(code=CODE, name="Perf Test")
            User.objects.create_user("owner", "Perf-pass-123", company=company, role="owner", full_name="Chủ perf")
            staff = [User.objects.create_user(f"nv{i}", "Perf-pass-123", company=company, role="staff",
                                              full_name=f"Nhân viên {i}") for i in range(30)]
            factories = Factory.objects.bulk_create([Factory(company=company, name=f"Nhà máy {i:02d}", code=f"NM{i:02d}")
                                                     for i in range(40)])
            partners = RecruitmentEntity.objects.bulk_create([RecruitmentEntity(company=company, name=f"Đối tác {i}")
                                                              for i in range(15)])
            FactoryManager.objects.bulk_create([
                FactoryManager(company=company, factory=factories[(i * 3 + k) % len(factories)], staff=s)
                for i, s in enumerate(staff) for k in range(2)
            ])
        self.stdout.write(f"Công ty perf id={company.id}, owner=perf:owner / nv0..nv29, mật khẩu Perf-pass-123")

        ws = []
        for i in range(workers):
            name = f"{rnd.choice(HO)} {rnd.choice(DEM)} {rnd.choice(TEN)}"
            ws.append(Worker(
                company=company, full_name=name, uid=f"PF{i:07d}", employee_code=f"E{i:06d}",
                phone=f"09{rnd.randrange(10**8):08d}", cccd=f"0{rnd.randrange(10**11):011d}",
                address=f"Thôn {rnd.randint(1, 20)}, xã {rnd.choice(TEN)}", bank_name="Vietcombank",
                bank_account_number=str(rnd.randrange(10**9, 10**10)), lcb=5_200_000,
            ))
        bulk(Worker, ws)
        ws = list(Worker.objects.filter(company=company).only("id", "full_name", "cccd").order_by("id"))
        self.stdout.write(f"{len(ws)} người lao động")

        hs = []
        for w in ws:
            n = rnd.choices([1, 2, 3, 4, 6], weights=[30, 30, 20, 12, 8])[0]
            start = today - timedelta(days=rnd.randint(60, 1500))
            for k in range(n):
                join = start
                last = k == n - 1
                working = last and rnd.random() < 0.45
                leave = None if working else join + timedelta(days=rnd.randint(15, 240))
                if leave and leave > today:
                    leave = today - timedelta(days=1)
                hs.append(EmploymentHistory(
                    company=company, worker_id=w.id, factory=rnd.choice(factories),
                    recruiter_staff=rnd.choice(staff) if rnd.random() < 0.8 else None,
                    recruiter_partner=rnd.choice(partners) if rnd.random() < 0.2 else None,
                    uid=f"H{len(hs):08d}", employee_code=f"MN{rnd.randrange(10**6):06d}", join_date=join,
                    leave_date=leave, status="working" if working else "left",
                    worker_name_snapshot=w.full_name, worker_cccd_snapshot=w.cccd,
                ))
                start = (leave or today) + timedelta(days=rnd.randint(1, 30))
                if start >= today:
                    break
        bulk(EmploymentHistory, hs)
        self.stdout.write(f"{len(hs)} lịch sử đi làm")

        hist = list(EmploymentHistory.objects.filter(company=company).values_list("id", "join_date", "leave_date"))
        months = [(today.replace(day=1) - timedelta(days=30 * k)).strftime("%Y-%m") for k in range(12)]
        mh = []
        for hid, join, leave in hist:
            for m in months:
                if join.strftime("%Y-%m") <= m <= (leave or today).strftime("%Y-%m"):
                    mh.append(EmployeeMonthlyHours(company=company, employment_history_id=hid, month=m,
                                                   regular_hours=rnd.randint(150, 208), overtime_hours=rnd.randint(0, 90)))
        bulk(EmployeeMonthlyHours, mh)
        self.stdout.write(f"{len(mh)} giờ công tháng")

        adv = [Advance(company=company, worker_id=rnd.choice(ws).id, amount=rnd.choice([500_000, 1_000_000, 2_000_000]),
                       status=rnd.choice(["pending", "recruiter_approved", "accepted", "rejected", "accepted"]),
                       recruiter=rnd.choice(staff), full_name="x")
               for _ in range(workers // 2)]
        bulk(Advance, adv)
        self.stdout.write(f"{len(adv)} tạm ứng")

        att = []
        for w in ws[:attendance_workers]:
            for d in range(120):
                att.append(AttendanceRecord(company=company, worker_id=w.id, date=today - timedelta(days=d),
                                            hc_hours=8, ot_hours=rnd.choice([0, 2, 3])))
            if len(att) >= 200_000:
                bulk(AttendanceRecord, att)
                att = []
        bulk(AttendanceRecord, att)
        self.stdout.write(f"chấm công ngày: {attendance_workers * 120}")
        with connection.cursor() as c:
            c.execute("ANALYZE")
        self.stdout.write(self.style.SUCCESS("Xong."))
