"""Dữ liệu mẫu để test giao diện / phân quyền trên một công ty có sẵn.

    python manage.py seed_demo --company hl --password <mật-khẩu-cho-tài-khoản-demo>
    python manage.py seed_demo --company hl --clear      # xoá sạch dữ liệu mẫu

Mọi bản ghi tạo ra có legacy_id bắt đầu bằng "seed-" → chạy lại không nhân đôi, `--clear` xoá đúng phần này.
Tài khoản demo (username "demo.*"):
  demo.qlnm   staff — quản lý nhà máy "Foxconn Quế Võ" (QLNM)
  demo.nvtd   staff — nhân viên tuyển dụng, tuyển người vào nhiều nhà máy (NVTD)
  demo.nld1…3 worker — NLĐ có tài khoản để thử app người lao động
"""

import random
from datetime import timedelta
from types import SimpleNamespace

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from apps.accounts.models import User
from apps.approvals.models import Complaint
from apps.companies.models import Company
from apps.payroll.models import Advance, AttendanceRecord, EmployeeMonthlyHours, SalaryHold
from apps.trash.models import DeletedRecord
from apps.trash.services import move_to_trash
from apps.workforce.models import EmploymentHistory, Factory, FactoryManager, Worker

TAG = "seed-"

LAST = ["Nguyễn", "Trần", "Lê", "Phạm", "Hoàng", "Vũ", "Đặng", "Bùi", "Đỗ", "Ngô"]
MIDDLE = ["Văn", "Thị", "Minh", "Thu", "Đức", "Ngọc", "Quang", "Thanh"]
FIRST = ["An", "Bình", "Châu", "Dũng", "Giang", "Hà", "Hùng", "Lan", "Linh", "Mai", "Nam", "Phúc", "Quỳnh",
         "Sơn", "Tâm", "Trang", "Tuấn", "Yến"]
BANKS = ["Vietcombank", "VietinBank", "BIDV", "MB Bank", "Techcombank", "Agribank"]
TOWNS = ["Bắc Ninh", "Bắc Giang", "Thái Bình", "Nam Định", "Thanh Hoá", "Nghệ An", "Hà Tĩnh", "Phú Thọ"]


class Command(BaseCommand):
    help = "Tạo / xoá dữ liệu mẫu (nhà máy, staff QLNM/NVTD, NLĐ, chấm công, tạm ứng, giữ lương, khiếu nại, mục Đã xoá)."

    def add_arguments(self, parser):
        parser.add_argument("--company", default="hl", help="Mã công ty (mặc định hl)")
        parser.add_argument("--password", help="Mật khẩu cho các tài khoản demo.* (bắt buộc khi tạo)")
        parser.add_argument("--clear", action="store_true", help="Xoá dữ liệu mẫu thay vì tạo")

    def handle(self, *args, **opts):
        company = Company.objects.filter(code=opts["company"]).first()
        if company is None:
            raise CommandError(f"Không có công ty mã {opts['company']!r}")
        self.c = company
        if opts["clear"]:
            with transaction.atomic():
                self._clear()
            return
        if not opts["password"]:
            raise CommandError("Cần --password cho các tài khoản demo.")
        self.rng = random.Random(2026)
        self.today = timezone.localdate()
        with transaction.atomic():
            self._seed(opts["password"])

    # ------------------------------------------------------------------ helpers
    def _obj(self, model, key, **fields):
        obj, _ = model.objects.update_or_create(company=self.c, legacy_id=f"{TAG}{key}", defaults=fields)
        return obj

    def _user(self, key, username, password, role, full_name, phone=""):
        user = User.objects.filter(company=self.c, legacy_id=f"{TAG}{key}").first()
        if user is None:
            user = User.objects.create_user(username, password, company=self.c, role=role, full_name=full_name,
                                            phone=phone, legacy_id=f"{TAG}{key}")
        else:
            user.role, user.full_name, user.phone, user.is_active = role, full_name, phone, True
            user.set_password(password)
            user.save()
        return user

    def _name(self):
        r = self.rng
        return f"{r.choice(LAST)} {r.choice(MIDDLE)} {r.choice(FIRST)}"

    def _d(self, days):
        return self.today - timedelta(days=days)

    # ------------------------------------------------------------------ seed
    def _seed(self, password):
        c, r = self.c, self.rng
        admin = User.objects.filter(company=c, role__in=("owner", "admin"), is_active=True).order_by("id").first()
        qlnm = self._user("u-qlnm", "demo.qlnm", password, "staff", "Demo QLNM Trần Hưng", "0901000001")
        nvtd = self._user("u-nvtd", "demo.nvtd", password, "staff", "Demo NVTD Lê Mai", "0901000002")

        fox = self._obj(Factory, "f-fox", name="Foxconn Quế Võ", code="FOX", address="KCN Quế Võ, Bắc Ninh",
                        hotline="0222 3600 000", attendance_cutoff_day=25)
        sam = self._obj(Factory, "f-sam", name="Samsung Yên Phong", code="SEV", address="KCN Yên Phong, Bắc Ninh",
                        hotline="0222 3696 000", attendance_cutoff_day=20)
        lux = self._obj(Factory, "f-lux", name="Luxshare Vân Trung", code="LUX", address="KCN Vân Trung, Bắc Giang")
        self._obj(FactoryManager, "fm-qlnm-fox", factory=fox, staff=qlnm, active_from=self._d(400), active_to=None)
        # đã hết phân công Luxshare → không còn tính là QLNM ở đó
        self._obj(FactoryManager, "fm-qlnm-lux", factory=lux, staff=qlnm, active_from=self._d(400),
                  active_to=self._d(30), note="Đã bàn giao")

        # (key, nhà máy, vào cách đây N ngày, nghỉ cách đây N ngày | None, người tuyển)
        plans = [
            ("w01", fox, 120, None, nvtd), ("w02", fox, 60, None, nvtd), ("w03", fox, 25, None, None),
            ("w04", fox, 300, 40, nvtd),   # nghỉ 40 ngày: QLNM còn thấy cả chấm công (≤ 90)
            ("w05", fox, 400, 120, None),  # nghỉ 120 ngày: còn trong danh sách, hết xem lương
            ("w06", fox, 600, 250, None),  # nghỉ 250 ngày: hết phạm vi QLNM
            ("w07", sam, 90, None, nvtd), ("w08", sam, 45, None, nvtd), ("w09", sam, 200, None, None),
            ("w10", lux, 150, None, nvtd), ("w11", lux, 80, None, None),
            ("w12", sam, 15, None, qlnm),  # QLNM tự tuyển vào nhà máy khác
            ("w13", None, 0, None, None), ("w14", None, 0, None, None),  # mới đăng ký, chưa đi làm
        ]
        workers = {}
        for i, (key, factory, join, leave, recruiter) in enumerate(plans, start=1):
            name = self._name()
            w = self._obj(
                Worker, key, full_name=name, phone=f"09{r.randint(10000000, 99999999)}",
                gender=r.choice(["Nam", "Nữ"]), date_of_birth=self._d(r.randint(19 * 365, 38 * 365)),
                cccd=f"0{r.randint(10, 99)}{r.randint(100000000, 999999999)}", address=f"{r.choice(TOWNS)}",
                bank_name=r.choice(BANKS), bank_account_number=str(r.randint(10 ** 9, 10 ** 10 - 1)),
                bank_account_name=name.upper(), uid=f"DM{i:03d}", employee_code=f"NV{1000 + i}",
                approval_status="pending" if key in ("w13", "w14") else "approved",
            )
            workers[key] = w
            if factory is not None:
                self._obj(EmploymentHistory, f"h-{key}", worker=w, factory=factory, join_date=self._d(join),
                          leave_date=self._d(leave) if leave else None, status="left" if leave else "working",
                          recruiter_staff=recruiter, uid=w.uid, employee_code=w.employee_code,
                          worker_name_snapshot=name, worker_cccd_snapshot=w.cccd)
        # w04 từng làm Samsung do NVTD tuyển, rồi chuyển sang Foxconn
        self._obj(EmploymentHistory, "h-w04-old", worker=workers["w04"], factory=sam, join_date=self._d(500),
                  leave_date=self._d(310), status="left", recruiter_staff=nvtd,
                  worker_name_snapshot=workers["w04"].full_name)

        # NLĐ có tài khoản
        for n, key in enumerate(("w01", "w07", "w13"), start=1):
            w = workers[key]
            u = self._user(f"u-nld{n}", f"demo.nld{n}", password, "worker", w.full_name, w.phone)
            Worker.objects.filter(pk=w.pk).update(user=u)

        # Chấm công 14 ngày gần nhất cho người đang làm (+ w04 trước khi nghỉ)
        for key, (_, factory, join, leave, _) in zip(workers, plans, strict=False):
            if factory is None:
                continue
            for back in range(14):
                day = self._d(back + (leave or 0))
                if day.weekday() == 6 or back > join:
                    continue
                self._obj(AttendanceRecord, f"a-{key}-{back}", worker=workers[key], date=day,
                          shift="night" if (back // 7) % 2 else "day", note="")

        # Tạm ứng — đủ các trạng thái của luồng NLĐ → người tuyển → admin → giải ngân / thu hồi
        adv = [
            ("ad1", "w01", 500_000, "pending", None, nvtd, {}),
            ("ad2", "w02", 1_000_000, "recruiter_approved", nvtd, nvtd, {"recruiter_note": "Đi làm đủ công"}),
            ("ad3", "w07", 800_000, "accepted", nvtd, nvtd, {"resolved_at": timezone.now(), "payout_method": "bank_transfer"}),
            ("ad4", "w08", 1_500_000, "accepted", nvtd, nvtd, {"resolved_at": timezone.now(), "disbursed": True,
                                                               "disbursed_at": timezone.now(), "payout_method": "cash"}),
            ("ad5", "w03", 2_000_000, "rejected", None, None, {"admin_note": "Chưa đủ 7 ngày công", "resolved_at": timezone.now()}),
            ("ad6", "w10", 700_000, "accepted", nvtd, nvtd, {"disbursed": True, "disbursed_at": timezone.now(),
                                                             "recovery_status": "recovered", "recovered_at": timezone.now()}),
            ("ad7", "w12", 300_000, "pending", qlnm, qlnm, {}),
        ]
        for key, wkey, amount, status, requested_by, recruiter, extra in adv:
            w = workers[wkey]
            self._obj(Advance, key, worker=w, amount=amount, status=status, requested_by=requested_by,
                      recruiter=recruiter, full_name=w.full_name, phone=w.phone, employee_code=w.employee_code,
                      company_name=c.name, reason=r.choice(["Ốm đau", "Tiền nhà", "Về quê", "Đóng học cho con"]),
                      bank_name=w.bank_name, bank_account_number=w.bank_account_number,
                      bank_account_name=w.bank_account_name, **extra)

        # Giữ lương — chỉ cho người do NVTD tuyển (đúng rule tạo của staff)
        now = timezone.now()
        holds = [
            ("sh1", "w01", "received", {}),
            ("sh2", "w02", "approved", {"approved_by": admin, "approved_at": now}),
            ("sh3", "w07", "rejected", {"rejected_by": admin, "rejected_at": now, "rejection_reason": "Sai số tài khoản"}),
            ("sh4", "w08", "disbursed", {"approved_by": admin, "approved_at": now, "disbursed_by": admin, "disbursed_at": now}),
            ("sh5", "w10", "cancelled", {"cancelled_at": now}),
        ]
        for key, wkey, status, extra in holds:
            w = workers[wkey]
            h = EmploymentHistory.objects.get(company=c, legacy_id=f"{TAG}h-{wkey}")
            self._obj(SalaryHold, key, worker=w, employment_history=h, staff=nvtd, factory=h.factory,
                      worker_name=w.full_name, employee_code=w.employee_code, company_name=c.name,
                      staff_bank_name="Vietcombank", staff_bank_account_number="0011000123456",
                      staff_bank_account_name="LE MAI", amount=r.choice([500_000, 1_000_000, 1_200_000]),
                      content="Giữ lương tháng trước, chờ NLĐ đủ 30 ngày", status=status, **extra)

        # Khiếu nại
        for key, wkey, status, content in [
            ("cp1", "w01", "pending", "Thiếu 2 ngày công tuần trước"),
            ("cp2", "w07", "accepted", "Sai tiền chuyên cần"),
            ("cp3", "w11", "rejected", "Xin đổi ca"),
            ("cp4", "w04", "pending", "Chưa nhận lương tháng cuối"),
        ]:
            w = workers[wkey]
            self._obj(Complaint, key, worker=w, content=content, status=status, full_name=w.full_name,
                      phone=w.phone, company_name=c.name,
                      admin_note="Đã kiểm tra" if status != "pending" else "",
                      resolved_at=timezone.now() if status != "pending" else None)

        # Giờ công 3 tháng gần nhất (xếp hạng giờ công)
        for h in EmploymentHistory.objects.filter(company=c, legacy_id__startswith=TAG):
            for back in range(3):
                first = (self.today.replace(day=1) - timedelta(days=back * 28)).replace(day=1)
                if h.join_date > first.replace(day=28) or (h.leave_date and h.leave_date < first):
                    continue
                self._obj(EmployeeMonthlyHours, f"mh-{h.legacy_id[len(TAG):]}-{back}", employment_history=h,
                          month=first.strftime("%Y-%m"), regular_hours=r.choice([176, 192, 208]),
                          overtime_hours=r.choice([0, 12, 24, 40, 56]))

        self._seed_trash(admin, workers, fox)
        self.stdout.write(self.style.SUCCESS(
            f"Đã tạo dữ liệu mẫu cho {c.name}: {len(workers)} NLĐ, 3 nhà máy, staff demo.qlnm / demo.nvtd, "
            f"NLĐ demo.nld1..3."))

    def _seed_trash(self, admin, workers, factory):
        """Vài bản ghi đã xoá để thử mục Đã xoá (chỉ tạo 1 lần)."""
        existing = DeletedRecord.objects.filter(company=self.c, snapshot__0__fields__legacy_id__startswith=TAG)
        if existing.exists() or admin is None:
            return
        req = SimpleNamespace(company=self.c, user=admin, role=admin.role)
        dup = self._obj(Worker, "w-dup", full_name=workers["w02"].full_name, phone=workers["w02"].phone, uid="DM-DUP")
        self._obj(EmploymentHistory, "h-w-dup", worker=dup, factory=factory, join_date=self._d(10),
                  worker_name_snapshot=dup.full_name)
        self._obj(AttendanceRecord, "a-w-dup", worker=dup, date=self._d(1))
        move_to_trash(req, "workers", dup)  # hồ sơ trùng → xoá kèm lịch sử + chấm công
        adv = self._obj(Advance, "ad-del", worker=workers["w03"], amount=250_000, full_name=workers["w03"].full_name,
                        reason="Báo nhầm")
        move_to_trash(req, "advances", adv)
        cp = self._obj(Complaint, "cp-del", worker=workers["w09"], content="Gửi trùng", full_name=workers["w09"].full_name)
        move_to_trash(req, "complaints", cp)

    # ------------------------------------------------------------------ clear
    def _clear(self):
        c, seed = self.c, {"company": self.c, "legacy_id__startswith": TAG}
        counts = {}
        trash = DeletedRecord.objects.filter(company=c, snapshot__0__fields__legacy_id__startswith=TAG)
        counts["Đã xoá"] = trash.delete()[0]
        for model in (SalaryHold, Advance, Complaint, AttendanceRecord, EmployeeMonthlyHours, EmploymentHistory, Worker, FactoryManager, Factory):
            counts[model.__name__] = model.objects.filter(**seed).delete()[0]
        counts["User"] = User.objects.filter(company=c, legacy_id__startswith=TAG).delete()[0]
        self.stdout.write(self.style.SUCCESS(f"Đã xoá dữ liệu mẫu của {c.name}: {counts}"))
