"""Nhập dữ liệu từ thư mục backup PocketBase (định dạng của newJob/scripts/migrate-jobconnect-to-hl.mjs).

Cấu trúc backup:
    <backup>/records/<collection>.json   danh sách record (đã loại mật khẩu)
    <backup>/files/<collection>/<recordId>/<filename>
    <backup>/files-manifest.json          [{collection, recordId, field, filename, path, size, sha256}]
    <backup>/schema-source.json           schema collection PocketBase

Chạy lặp lại được (idempotent): mỗi bản ghi lưu `legacy_id` = ID PocketBase, lần sau cập nhật thay vì tạo mới.
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import re
import shutil
from collections import defaultdict
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import transaction

from apps.accounts.models import Profile, User
from apps.approvals.models import ApprovalRequest, ApprovalResponse, Complaint
from apps.audit.models import StaffActionLog
from apps.chat.models import ChatJoinRequest, ChatMessage, ChatRoom, ChatRoomMember, PushSubscription
from apps.companies.models import Company, CompanyFile, CompanySettings, UidCounter
from apps.companies.storage import ensure_company_dirs
from apps.content.models import Guide, GuideDocument, Recruitment, TransportContact
from apps.office.models import (
    NotebookCategory,
    NotebookEntry,
    WorkProgressStatus,
    WorkProgressTab,
    WorkProgressTask,
)
from apps.payroll.models import (
    Advance,
    AttendanceBatch,
    AttendanceItem,
    AttendanceRecord,
    EmployeeMonthlyHours,
    SalaryBatch,
    SalaryHold,
    SalaryItem,
)
from apps.realtime.utils import muted
from apps.workforce.models import (
    CccdVersion,
    EmploymentHistory,
    Factory,
    FactoryManager,
    RecruitmentArea,
    RecruitmentEntity,
    Worker,
)

VN = ZoneInfo("Asia/Ho_Chi_Minh")
SKIPPED_PREFIXES = ("garden_", "minesweeper", "counter", "game_", "gem")
ROLE_MAP = {"admin": User.Role.ADMIN, "staff": User.Role.STAFF}


class DryRunRollback(Exception):
    pass


# --- Chuyển kiểu ------------------------------------------------------------
def s(v) -> str:
    return "" if v is None else str(v).strip()


def num(v) -> Decimal:
    if v in (None, ""):
        return Decimal(0)
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return Decimal(0)


def intn(v) -> int | None:
    if v in (None, "", 0):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def dt(v) -> datetime | None:
    if not v:
        return None
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None


def d(v):
    """Ngày của PocketBase lưu dạng UTC → đổi sang giờ VN rồi lấy ngày (tránh lệch 1 ngày quanh nửa đêm)."""
    value = dt(v)
    return value.astimezone(VN).date() if value else None


def j(v):
    return v if v not in ("", None) else None


class PocketBaseImporter:
    def __init__(self, backup_dir: Path, company: Company, temp_password: str | None, dry_run: bool, log):
        self.root = backup_dir
        self.company = company
        self.temp_password = temp_password
        self.dry_run = dry_run
        self.log = log
        self.maps: dict[str, dict[str, object]] = defaultdict(dict)
        self.pb_users: dict[str, dict] = {}
        self.workers: dict[str, Worker] = {}
        self.stats: dict[str, dict[str, int]] = defaultdict(lambda: {"source": 0, "created": 0, "updated": 0, "skipped": 0})
        self.warnings: list[str] = []
        self.manifest = self._load_manifest()

    # --- Tiện ích ---------------------------------------------------------
    def load(self, name: str) -> list[dict]:
        path = self.root / "records" / f"{name}.json"
        if not path.exists():
            return []
        data = json.loads(path.read_text(encoding="utf-8"))
        self.stats[name]["source"] = len(data)
        return data

    def _load_manifest(self) -> dict[tuple[str, str, str], dict]:
        path = self.root / "files-manifest.json"
        if not path.exists():
            return {}
        items = json.loads(path.read_text(encoding="utf-8"))
        return {(i["collection"], i["recordId"], i["filename"]): i for i in items}

    def warn(self, msg: str):
        self.warnings.append(msg)

    def user(self, pb_id: str, ctx: str = "") -> User | None:
        if not pb_id:
            return None
        obj = self.maps["users"].get(pb_id)
        if obj is None:
            self.warn(f"{ctx}: không tìm thấy user {pb_id}")
        return obj

    def rel(self, coll: str, pb_id: str, ctx: str = ""):
        if not pb_id:
            return None
        obj = self.maps[coll].get(pb_id)
        if obj is None:
            self.warn(f"{ctx}: không tìm thấy {coll} {pb_id}")
        return obj

    def worker(self, pb_user_id: str, ctx: str = "") -> Worker | None:
        """Hồ sơ lao động của 1 user PocketBase; tạo khi cần (kể cả staff được tham chiếu như NLĐ)."""
        if not pb_user_id:
            return None
        if pb_user_id in self.workers:
            return self.workers[pb_user_id]
        rec = self.pb_users.get(pb_user_id)
        if rec is None:
            self.warn(f"{ctx}: không tìm thấy NLĐ {pb_user_id}")
            return None
        obj = self.upsert(Worker, "workers", rec, {
            "user": self.maps["users"].get(pb_user_id),
            "uid": s(rec.get("uid")),
            "employee_code": s(rec.get("employee_code")),
            "full_name": s(rec.get("full_name")),
            "phone": s(rec.get("phone")),
            "email": s(rec.get("email")),
            "gender": s(rec.get("gender")),
            "date_of_birth": d(rec.get("date_of_birth")),
            "address": s(rec.get("address")),
            "cccd": s(rec.get("cccd")),
            "cccd_issue_date": d(rec.get("cccd_issue_date")),
            "bank_name": s(rec.get("bank_name")),
            "bank_account_number": s(rec.get("bank_account_number")),
            "bank_account_name": s(rec.get("bank_account_name")),
            "bank_account_note": s(rec.get("bank_account_note")),
            "bank_info": j(rec.get("bankInfo")),
            "bank_info_status": s(rec.get("bankInfoStatus")),
            "lcb": num(rec.get("lcb")),
            "chuyen_can": num(rec.get("chuyen_can")),
            "doi_song": num(rec.get("doi_song")),
            "tham_nien": num(rec.get("tham_nien")),
            "default_hc_hours": num(rec.get("default_hc_hours")),
            "default_ot_hours": num(rec.get("default_ot_hours")),
            "attendance_cutoff_day": intn(rec.get("attendance_cutoff_day")),
            "approval_status": s(rec.get("approvalStatus")) or "approved",
            "status": s(rec.get("status")) or "active",
            "chat_blocked": bool(rec.get("chat_blocked")),
            "company_text": s(rec.get("company")),
            "extra": {k: rec.get(k) for k in ("rows", "summary", "text", "approved") if rec.get(k) not in (None, "")} or None,
        })
        if obj is not None:
            self.workers[pb_user_id] = obj
        return obj

    def file(self, coll: str, rec: dict, filename: str, category: str) -> CompanyFile | None:
        if not filename:
            return None
        src = self.root / "files" / coll / rec["id"] / filename
        if not src.exists():
            self.warn(f"{coll}/{rec['id']}: thiếu file {filename}")
            return None
        rel_path = f"{self.company.code}/{category}/pocketbase/{coll}/{rec['id']}/{filename}"
        existing = CompanyFile.objects.filter(company=self.company, file=rel_path).first()
        if existing:
            return existing
        meta = self.manifest.get((coll, rec["id"], filename))
        if meta and meta.get("sha256"):
            digest = hashlib.sha256(src.read_bytes()).hexdigest()
            if digest != meta["sha256"]:
                self.warn(f"{coll}/{rec['id']}/{filename}: sai checksum, vẫn nhập")
        if self.dry_run:
            return None
        dest = Path(settings.MEDIA_ROOT) / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        obj = CompanyFile.objects.create(
            company=self.company,
            category=category,
            file=rel_path,
            original_name=filename,
            size=src.stat().st_size,
            content_type=mimetypes.guess_type(filename)[0] or "",
        )
        self.stats["files"]["created"] += 1
        return obj

    def files(self, coll: str, rec: dict, field: str, category: str) -> list[CompanyFile]:
        names = rec.get(field) or []
        if isinstance(names, str):
            names = [names]
        return [f for f in (self.file(coll, rec, n, category) for n in names) if f]

    def upsert(self, model, coll: str, rec: dict, values: dict, m2m: dict | None = None, required=()):
        missing = [k for k in required if values.get(k) is None]
        if missing:
            self.warn(f"{coll}/{rec['id']}: bỏ qua vì thiếu {', '.join(missing)}")
            self.stats[coll]["skipped"] += 1
            return None
        try:
            with transaction.atomic():
                obj = model.objects.filter(company=self.company, legacy_id=rec["id"]).first()
                created = obj is None
                if created:
                    obj = model(company=self.company, legacy_id=rec["id"])
                for k, v in values.items():
                    setattr(obj, k, v)
                obj.save()
                for k, vals in (m2m or {}).items():
                    getattr(obj, k).set([v for v in vals if v is not None])
                stamps = {k: v for k, v in (("created_at", dt(rec.get("created"))), ("updated_at", dt(rec.get("updated")))) if v}
                if stamps:
                    model.objects.filter(pk=obj.pk).update(**stamps)
        except Exception as exc:  # noqa: BLE001
            self.warn(f"{coll}/{rec['id']}: lỗi {type(exc).__name__}: {exc}")
            self.stats[coll]["skipped"] += 1
            return None
        self.stats[coll]["created" if created else "updated"] += 1
        self.maps[coll][rec["id"]] = obj
        return obj

    # --- Các bước ----------------------------------------------------------
    def run(self) -> dict:
        try:
            with transaction.atomic(), muted():
                ensure_company_dirs(self.company.code)
                self.import_users()
                self.import_settings()
                self.import_simple()
                if self.dry_run:
                    raise DryRunRollback()
        except DryRunRollback:
            pass
        skipped = sorted(
            p.stem for p in (self.root / "records").glob("*.json") if p.stem.startswith(SKIPPED_PREFIXES)
        )
        return {"stats": dict(self.stats), "warnings": self.warnings, "skipped_collections": skipped}

    def import_users(self):
        for rec in self.load("users"):
            self.pb_users[rec["id"]] = rec
            username = re.sub(r"[^\w.@+-]", "_", s(rec.get("username")) or rec["id"]).lower()
            user = User.objects.filter(company=self.company, legacy_id=rec["id"]).first()
            if user is None:
                # Tài khoản tạo tay trước đó (chưa có legacy_id) trùng username → gắn vào
                user = User.objects.filter(company=self.company, username=username, legacy_id="").first()
            created = user is None
            if created:
                # PocketBase phân biệt hoa/thường (NV02 ≠ nv02), hệ thống mới thì không → thêm hậu tố
                base, n = username, 1
                while User.objects.filter(company=self.company, username=username).exists():
                    n += 1
                    username = f"{base}-{n}"
                if username != base:
                    self.warn(f"users/{rec['id']}: username '{rec.get('username')}' trùng (không phân biệt hoa thường) → đổi thành '{username}'")
                user = User(company=self.company, username=username, legacy_id=rec["id"], must_change_password=True)
                if self.temp_password:
                    user.set_password(self.temp_password)
                else:
                    user.set_unusable_password()
            user.legacy_id = rec["id"]
            user.role = ROLE_MAP.get(s(rec.get("role")), User.Role.WORKER)
            user.full_name = s(rec.get("full_name"))
            user.email = s(rec.get("email"))
            user.phone = s(rec.get("phone"))
            user.is_active = s(rec.get("status")) != "disabled"
            user.date_joined = dt(rec.get("created")) or user.date_joined
            user.last_login = dt(rec.get("lastLogin") or rec.get("last_login"))
            if rec.get("must_change_password"):
                user.must_change_password = True
            user.save()
            Profile.objects.update_or_create(user=user, defaults={
                "gender": s(rec.get("gender")),
                "date_of_birth": d(rec.get("date_of_birth")),
                "address": s(rec.get("address")),
                "cccd": s(rec.get("cccd")),
                "cccd_issue_date": d(rec.get("cccd_issue_date")),
                "bank_name": s(rec.get("bank_name")),
                "bank_account_number": s(rec.get("bank_account_number")),
                "bank_account_name": s(rec.get("bank_account_name")),
                "avatar": self.file("users", rec, s(rec.get("avatar")), "avatars"),
            })
            self.maps["users"][rec["id"]] = user
            self.stats["users"]["created" if created else "updated"] += 1

        for pb_id, rec in self.pb_users.items():
            if ROLE_MAP.get(s(rec.get("role"))) is None:  # NLĐ → có hồ sơ lao động
                self.worker(pb_id, "users")

    def import_settings(self):
        records = self.load("app_settings")
        if not records:
            return
        rec = records[0]
        if len(records) > 1:
            self.warn(f"app_settings có {len(records)} bản ghi, chỉ lấy bản đầu tiên")
        obj, created = CompanySettings.objects.get_or_create(company=self.company)
        values = {
            "legacy_id": rec["id"],
            "display_name": s(rec.get("name")),
            "company_name": s(rec.get("company_name")),
            "slogan": s(rec.get("slogan")),
            "address": s(rec.get("address")),
            "hotline": s(rec.get("hotline")),
            "email": s(rec.get("email")),
            "about": s(rec.get("about")),
            "require_approval": bool(rec.get("requireApproval")),
            "advance_limit": num(rec.get("advance_limit")),
            "advance_rules": s(rec.get("advance_rules")),
            "account_code_prefix": s(rec.get("account_code_prefix")),
            "allow_advance_after_leave": bool(rec.get("allow_advance_after_leave")),
            "advance_reporting_enabled": bool(rec.get("advance_reporting_enabled")),
            "staff_employment_factory_scope": "all" if rec.get("staff_employment_factory_scope") == "all" else "assigned",
            "extra": {"companies": rec.get("companies")} if rec.get("companies") else None,
            "logo": self.file("app_settings", rec, s(rec.get("logo")), "branding"),
        }
        for k, v in values.items():
            setattr(obj, k, v)
        obj.save()
        obj.install_guide_images.set(self.files("app_settings", rec, "install_guide_images", "branding"))
        self.stats["app_settings"]["created" if created else "updated"] += 1

    def import_simple(self):  # noqa: C901 — danh sách tuyến tính theo thứ tự phụ thuộc
        u, w, r = self.user, self.worker, self.rel

        for x in self.load("uid_counters"):
            self.upsert(UidCounter, "uid_counters", x, {
                "counter_key": s(x.get("counter_key")), "counter_type": s(x.get("counter_type")),
                "prefix": s(x.get("prefix")), "period": s(x.get("period")),
                "current_value": int(x.get("current_value") or 0), "updated_by": u(x.get("updated_by")),
                "note": s(x.get("note")),
            })

        for x in self.load("factories"):
            self.upsert(Factory, "factories", x, {
                "code": s(x.get("code")), "name": s(x.get("name")), "address": s(x.get("address")),
                "hotline": s(x.get("hotline")), "attendance_cutoff_day": intn(x.get("attendance_cutoff_day")),
                "status": s(x.get("status")) or "active", "note": s(x.get("note")),
                "advance_limit": num(x.get("advance_limit")),
            })
        for x in self.load("recruitment_entities"):
            self.upsert(RecruitmentEntity, "recruitment_entities", x, {
                "name": s(x.get("name")), "address": s(x.get("address")), "hotline": s(x.get("hotline")),
                "note": s(x.get("note")), "status": s(x.get("status")) or "active",
                "legacy_user_id": s(x.get("legacy_user_id")), "legacy_username": s(x.get("legacy_username")),
            })
        for x in self.load("recruitment_areas"):
            self.upsert(RecruitmentArea, "recruitment_areas", x, {"name": s(x.get("name")), "note": s(x.get("note"))})
        for x in self.load("factory_managers"):
            ctx = f"factory_managers/{x['id']}"
            self.upsert(FactoryManager, "factory_managers", x, {
                "factory": r("factories", x.get("factory"), ctx), "staff": u(x.get("staff"), ctx),
                "active_from": d(x.get("active_from")), "active_to": d(x.get("active_to")),
                "status": s(x.get("status")) or "active", "note": s(x.get("note")),
            }, required=("factory", "staff"))

        for x in self.load("cccd_versions"):
            ctx = f"cccd_versions/{x['id']}"
            self.upsert(CccdVersion, "cccd_versions", x, {
                "worker": w(x.get("user"), ctx), "cccd_number": s(x.get("cccd_number")),
                "front_image": self.file("cccd_versions", x, s(x.get("front_image")), "documents"),
                "back_image": self.file("cccd_versions", x, s(x.get("back_image")), "documents"),
                "is_current": bool(x.get("is_current")), "note": s(x.get("note")),
            })
        for x in self.load("employment_histories"):
            ctx = f"employment_histories/{x['id']}"
            self.upsert(EmploymentHistory, "employment_histories", x, {
                "worker": w(x.get("user"), ctx), "factory": r("factories", x.get("factory"), ctx),
                "main_house": r("recruitment_entities", x.get("main_house"), ctx),
                "recruiter_staff": u(x.get("recruiter_staff"), ctx),
                "recruiter_partner": r("recruitment_entities", x.get("recruiter_partner"), ctx),
                "cccd_version": r("cccd_versions", x.get("cccd_version"), ctx),
                "uid": s(x.get("uid")), "employee_code": s(x.get("employee_code")),
                "join_date": d(x.get("join_date")), "leave_date": d(x.get("leave_date")),
                "status": s(x.get("status")) or "working", "note": s(x.get("note")),
                "worker_name_snapshot": s(x.get("worker_name_snapshot")),
                "worker_cccd_snapshot": s(x.get("worker_cccd_snapshot")),
                "worker_tax_code_snapshot": s(x.get("worker_tax_code_snapshot")),
                "worker_address_snapshot": s(x.get("worker_address_snapshot")),
                "worker_date_of_birth_snapshot": d(x.get("worker_date_of_birth_snapshot")),
                "hometown_snapshot": s(x.get("hometown_snapshot")),
                "cccd_issue_date": d(x.get("cccd_issue_date")),
                "legacy_ref": s(x.get("employment_histories")),
                "accumulated_seniority_days": intn(x.get("accumulated_seniority_days")) or 0,
            }, required=("worker", "factory", "join_date"))
        for x in self.load("employee_monthly_hours"):
            ctx = f"employee_monthly_hours/{x['id']}"
            self.upsert(EmployeeMonthlyHours, "employee_monthly_hours", x, {
                "employment_history": r("employment_histories", x.get("employment_history"), ctx),
                "month": s(x.get("month"))[:7], "regular_hours": num(x.get("regular_hours")),
                "overtime_hours": num(x.get("overtime_hours")),
            }, required=("employment_history",))

        # --- Chấm công / lương ---
        for x in self.load("attendance"):
            ctx = f"attendance/{x['id']}"
            self.upsert(AttendanceRecord, "attendance", x, {
                "worker": w(x.get("user"), ctx), "date": d(x.get("date")), "shift": s(x.get("shift")) or "day",
                "is_holiday": bool(x.get("is_holiday")), "is_sunday": bool(x.get("is_sunday")),
                "hc_hours": num(x.get("hc_hours")), "ot_hours": num(x.get("ot_hours")), "note": s(x.get("note")),
            }, required=("worker", "date"))
        for coll, model in (("check_attendance_batches", AttendanceBatch), ("check_salary_batches", SalaryBatch)):
            for x in self.load(coll):
                self.upsert(model, coll, x, {
                    "month": s(x.get("month")), "round_no": int(x.get("round_no") or 1), "note": s(x.get("note")),
                    "total_users": int(x.get("total_users") or 0), "total_rows": int(x.get("total_rows") or 0),
                    "source_file": self.file(coll, x, s(x.get("source_file")), "imports"),
                })
        for x in self.load("check_attendance_items"):
            ctx = f"check_attendance_items/{x['id']}"
            self.upsert(AttendanceItem, "check_attendance_items", x, {
                "batch": r("check_attendance_batches", x.get("batch"), ctx), "worker": w(x.get("user"), ctx),
                "month": s(x.get("month")), "round_no": int(x.get("round_no") or 1),
                "rows": j(x.get("rows")), "summary": j(x.get("summary")),
            })
        for x in self.load("check_salary_items"):
            ctx = f"check_salary_items/{x['id']}"
            self.upsert(SalaryItem, "check_salary_items", x, {
                "batch": r("check_salary_batches", x.get("batch"), ctx), "worker": w(x.get("user"), ctx),
                "month": s(x.get("month")), "round_no": int(x.get("round_no") or 1),
                "personal": j(x.get("personal")), "wage_lines": j(x.get("wage_lines")),
                "allowance_lines": j(x.get("allowance_lines")), "deduction_lines": j(x.get("deduction_lines")),
                "totals": j(x.get("totals")),
            })
        for x in self.load("advances"):
            ctx = f"advances/{x['id']}"
            self.upsert(Advance, "advances", x, {
                "worker": w(x.get("user"), ctx), "amount": num(x.get("amount")),
                "status": s(x.get("status")) or "pending", "employee_code": s(x.get("employee_code")),
                "full_name": s(x.get("full_name")), "company_name": s(x.get("company")), "phone": s(x.get("phone")),
                "reason": s(x.get("reason")), "join_date": d(x.get("join_date")),
                "requested_by": u(x.get("requested_by"), ctx), "recruiter": u(x.get("recruiter_id"), ctx),
                "recruiter_note": s(x.get("recruiter_note")), "admin_note": s(x.get("admin_note")),
                "resolved_at": dt(x.get("resolved_at")), "bank_name": s(x.get("bank_name")),
                "bank_account_number": s(x.get("bank_account_number")),
                "bank_account_name": s(x.get("bank_account_name")), "payout_method": s(x.get("payout_method")),
                "disbursed": bool(x.get("disbursed")), "disbursed_at": dt(x.get("disbursed_at")),
                "recovery_status": s(x.get("recovery_status")) or "none", "recovery_note": s(x.get("recovery_note")),
                "recovered_at": dt(x.get("recovered_at")),
            })
        for x in self.load("salary_holds"):
            ctx = f"salary_holds/{x['id']}"
            self.upsert(SalaryHold, "salary_holds", x, {
                "worker": w(x.get("worker"), ctx),
                "employment_history": r("employment_histories", x.get("employment_history"), ctx),
                "staff": u(x.get("staff"), ctx), "factory": r("factories", x.get("factory"), ctx),
                "worker_name": s(x.get("worker_name")), "employee_code": s(x.get("employee_code")),
                "company_name": s(x.get("company_name")), "staff_bank_name": s(x.get("staff_bank_name")),
                "staff_bank_account_number": s(x.get("staff_bank_account_number")),
                "staff_bank_account_name": s(x.get("staff_bank_account_name")),
                "amount": num(x.get("amount")), "content": s(x.get("content")),
                "status": s(x.get("status")) or "received",
                "approved_by": u(x.get("approved_by"), ctx), "approved_at": dt(x.get("approved_at")),
                "rejected_by": u(x.get("rejected_by"), ctx), "rejected_at": dt(x.get("rejected_at")),
                "rejection_reason": s(x.get("rejection_reason")),
                "disbursed_by": u(x.get("disbursed_by"), ctx), "disbursed_at": dt(x.get("disbursed_at")),
                "cancelled_at": dt(x.get("cancelled_at")),
            }, required=("worker", "employment_history", "staff", "factory"))

        # --- Phê duyệt / khiếu nại ---
        for x in self.load("approval_requests"):
            ctx = f"approval_requests/{x['id']}"
            self.upsert(ApprovalRequest, "approval_requests", x, {
                "title": s(x.get("title")), "content": s(x.get("content")), "amount": num(x.get("amount")),
                "creator": u(x.get("creator"), ctx), "status": s(x.get("status")) or "pending",
                "completed_at": dt(x.get("completed_at")),
            }, m2m={
                "admins": [u(a, ctx) for a in x.get("admins") or []],
                "images": self.files("approval_requests", x, "images", "documents"),
                "excel_files": self.files("approval_requests", x, "excel_files", "documents"),
            }, required=("creator",))
        for x in self.load("approval_responses"):
            ctx = f"approval_responses/{x['id']}"
            self.upsert(ApprovalResponse, "approval_responses", x, {
                "request": r("approval_requests", x.get("request"), ctx), "admin": u(x.get("admin"), ctx),
                "status": s(x.get("status")) or "pending", "note": s(x.get("note")),
                "responded_at": dt(x.get("responded_at")),
            }, required=("request", "admin"))
        for x in self.load("complaints"):
            ctx = f"complaints/{x['id']}"
            self.upsert(Complaint, "complaints", x, {
                "worker": w(x.get("user"), ctx), "type": s(x.get("type")) or "complaint",
                "content": s(x.get("content")), "advance_amount": num(x.get("advanceAmount")),
                "status": s(x.get("status")) or "pending", "full_name": s(x.get("full_name")),
                "company_name": s(x.get("company")), "phone": s(x.get("phone")),
                "admin_note": s(x.get("admin_note")), "resolved_at": dt(x.get("resolved_at")),
            })

        # --- Nội dung ---
        for x in self.load("recruitments"):
            self.upsert(Recruitment, "recruitments", x, {
                "company_name": s(x.get("company")), "area": s(x.get("area")), "map_url": s(x.get("map_url")),
                "interview_time": s(x.get("interview_time")), "genders": x.get("gender") or [],
                "salary_base": s(x.get("salary_base")), "allowance": s(x.get("allowance")),
                "short_term_salary": s(x.get("short_term_salary")), "bonus_other": s(x.get("bonus_other")),
                "documents": s(x.get("documents")), "notes": s(x.get("notes")),
                "introduction": s(x.get("introduction")), "admin_phone": s(x.get("admin_phone")),
                "recruitment_deadline": s(x.get("recruitment_deadline")),
                "production_qc": s(x.get("production_qc")), "production_qc_note": s(x.get("production_qc_note")),
                "work_posture": s(x.get("work_posture")), "environment": s(x.get("environment")),
                "employment_type": s(x.get("employment_type")), "is_active": bool(x.get("is_active")),
            }, m2m={"images": self.files("recruitments", x, "images", "documents")})
        for x in self.load("guides"):
            self.upsert(Guide, "guides", x, {
                "title": s(x.get("title")), "icon": s(x.get("icon")), "content": s(x.get("content")),
                "font_size": intn(x.get("font_size")), "order": int(x.get("order") or 0),
                "target_type": s(x.get("target_type")) or "all",
                "target_users": j(x.get("target_users")), "target_factories": j(x.get("target_factories")),
            })
        for x in self.load("guide_documents"):
            self.upsert(GuideDocument, "guide_documents", x, {
                "title": s(x.get("title")), "description": s(x.get("description")), "order": int(x.get("order") or 0),
            }, m2m={"files": self.files("guide_documents", x, "files", "documents")})
        for x in self.load("transport_contacts"):
            ctx = f"transport_contacts/{x['id']}"
            self.upsert(TransportContact, "transport_contacts", x, {
                "title": s(x.get("title")), "phone": s(x.get("phone")), "run_time": s(x.get("run_time")),
                "carrier_name": s(x.get("carrier_name")), "user": u(x.get("user"), ctx),
                "edited_by": u(x.get("edited_by"), ctx),
            })

        # --- Chat ---
        for x in self.load("chat_rooms"):
            self.upsert(ChatRoom, "chat_rooms", x, {
                "name": s(x.get("name")), "description": s(x.get("description")),
                "is_default": bool(x.get("is_default")), "created_by": u(x.get("created_by")),
            })
        for x in self.load("chat_room_members"):
            ctx = f"chat_room_members/{x['id']}"
            self.upsert(ChatRoomMember, "chat_room_members", x, {
                "room": r("chat_rooms", x.get("room"), ctx), "user": u(x.get("user"), ctx),
            }, required=("room", "user"))
        for x in self.load("chat_join_requests"):
            ctx = f"chat_join_requests/{x['id']}"
            self.upsert(ChatJoinRequest, "chat_join_requests", x, {
                "room": r("chat_rooms", x.get("room"), ctx), "user": u(x.get("user"), ctx),
                "status": s(x.get("status")) or "pending", "handled_by": u(x.get("handled_by"), ctx),
                "handled_at": dt(x.get("handled_at")),
            }, required=("room", "user"))
        general_room = None
        for x in self.load("group_chat_messages"):
            ctx = f"group_chat_messages/{x['id']}"
            room = r("chat_rooms", x.get("room"), ctx)
            if room is None and not x.get("room"):
                # Tin nhắn cũ trước khi có tính năng phòng → gom vào "Kênh chung"
                if general_room is None:
                    general_room = self.upsert(ChatRoom, "chat_rooms", {"id": "pb-general-room"}, {
                        "name": "Kênh chung", "description": "Tin nhắn nhóm từ trước khi có phòng chat",
                        "is_default": True,
                    })
                room = general_room
            self.upsert(ChatMessage, "group_chat_messages", x, {
                "room": room, "user": u(x.get("user"), ctx),
                "content": s(x.get("content")),
            }, required=("room",))
        for x in self.load("push_subscriptions"):
            ctx = f"push_subscriptions/{x['id']}"
            self.upsert(PushSubscription, "push_subscriptions", x, {
                "user": u(x.get("user"), ctx), "endpoint": s(x.get("endpoint")), "p256dh": s(x.get("p256dh")),
                "auth": s(x.get("auth")), "platform": s(x.get("platform")), "user_agent": s(x.get("userAgent")),
                "enabled": bool(x.get("enabled")), "last_seen": dt(x.get("lastSeen")),
            }, required=("user",))

        # --- Văn phòng ---
        for x in self.load("notebook_categories"):
            self.upsert(NotebookCategory, "notebook_categories", x, {
                "name": s(x.get("name")), "created_by": u(x.get("created_by")),
            })
        for x in self.load("notebook_entries"):
            ctx = f"notebook_entries/{x['id']}"
            self.upsert(NotebookEntry, "notebook_entries", x, {
                "date": d(x.get("date")), "category": r("notebook_categories", x.get("category"), ctx),
                "worker": w(x.get("worker"), ctx), "other_person": s(x.get("other_person")),
                "amount": num(x.get("amount")), "note": s(x.get("note")),
                "status": s(x.get("status")) or "pending", "created_by": u(x.get("created_by"), ctx),
            })
        for x in self.load("work_progress_tabs"):
            self.upsert(WorkProgressTab, "work_progress_tabs", x, {
                "name": s(x.get("name")), "position": int(x.get("position") or 0), "created_by": u(x.get("created_by")),
            })
        for x in self.load("work_progress_statuses"):
            ctx = f"work_progress_statuses/{x['id']}"
            self.upsert(WorkProgressStatus, "work_progress_statuses", x, {
                "tab": r("work_progress_tabs", x.get("tab"), ctx), "name": s(x.get("name")),
                "position": int(x.get("position") or 0), "created_by": u(x.get("created_by")),
            }, required=("tab",))
        for x in self.load("work_progress_tasks"):
            ctx = f"work_progress_tasks/{x['id']}"
            self.upsert(WorkProgressTask, "work_progress_tasks", x, {
                "tab": r("work_progress_tabs", x.get("tab"), ctx),
                "status": r("work_progress_statuses", x.get("status"), ctx), "name": s(x.get("name")),
                "position": int(x.get("position") or 0), "created_by": u(x.get("created_by")),
            }, required=("tab", "status"))

        # --- Nhật ký (cuối cùng vì tham chiếu mọi thứ) ---
        for x in self.load("staff_action_logs"):
            ctx = f"staff_action_logs/{x['id']}"
            self.upsert(StaffActionLog, "staff_action_logs", x, {
                "actor": u(x.get("actor"), ctx), "actor_role_snapshot": s(x.get("actor_role_snapshot")),
                "target_user": u(x.get("target_user"), ctx), "target_collection": s(x.get("target_collection")),
                "target_record": s(x.get("target_record")), "action": s(x.get("action")),
                "before": j(x.get("before")), "after": j(x.get("after")), "note": s(x.get("note")),
            })
