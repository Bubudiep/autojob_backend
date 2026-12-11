"""Sao lưu / khôi phục dữ liệu của MỘT công ty.

Backup = zip (mã hoá bằng mật khẩu, xem crypto.py) gồm:
  manifest.json            công ty, thời điểm, số bản ghi
  data/<app.Model>.json    bản ghi (định dạng serializer JSON của Django, giữ nguyên id)
  files/<đường dẫn>        nội dung file của CompanyFile

Khôi phục = "chỉ bù phần bị xoá": bản ghi / file có trong backup mà hiện không còn thì tạo lại với đúng id cũ;
không sửa, không xoá dữ liệu đang có. Bản ghi không tạo lại được (vd username đã có người dùng) → bỏ qua, báo lại.

An toàn: backup chỉ khôi phục vào đúng công ty đã xuất ra nó; mọi bản ghi phải thuộc công ty đó;
tài khoản khôi phục không bao giờ thành quản trị nền tảng / superuser; đường dẫn file không ra ngoài thư mục công ty.
"""

import json
import os
import shutil
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import DatabaseError, IntegrityError, connection, transaction
from django.utils import timezone

from apps.accounts.models import Profile, User
from apps.companies.models import Company, CompanyFile
from apps.companies.storage import company_root
from apps.realtime.utils import muted

from .crypto import decrypt_file, encrypt_file

FORMAT_VERSION = 1
# Có company nhưng KHÔNG đưa vào backup: quyền truy cập tạm của quản trị nền tảng, đăng ký push của thiết bị
EXCLUDED = {"accounts.CompanyAccessGrant", "chat.PushSubscription"}
# Thứ tự ưu tiên khi khôi phục (bảng được tham chiếu trước); còn lại xếp sau, khôi phục nhiều lượt nên thứ tự không bắt buộc
PRIORITY = ["accounts.User", "accounts.Profile", "companies.CompanyFile", "companies.CompanySettings",
            "companies.UidCounter", "modules.CompanyApp", "workforce.Factory", "workforce.RecruitmentEntity",
            "workforce.RecruitmentArea", "workforce.Worker"]
MAX_ENTRIES = 2_000_000


class BackupError(Exception):
    """Lỗi hiển thị được cho người dùng."""


def backup_models() -> list:
    """Model chứa dữ liệu của công ty: có FK `company` tới Company (+ User, Profile)."""
    found = []
    for model in apps.get_models():
        label = model._meta.label
        if label in EXCLUDED or model is Company:
            continue
        has_company = any(
            f.name == "company" and f.is_relation and f.related_model is Company for f in model._meta.concrete_fields
        )
        if has_company or model is Profile:
            found.append(model)
    order = {label: i for i, label in enumerate(PRIORITY)}
    return sorted(found, key=lambda m: (order.get(m._meta.label, len(PRIORITY)), m._meta.label))


def _queryset(model, company):
    if model is Profile:
        return Profile.objects.filter(user__company=company)
    return model._default_manager.filter(company=company)


def _safe_file_path(company: Company, name: str) -> Path | None:
    """Đường dẫn tuyệt đối của file công ty; None nếu tên file trỏ ra ngoài thư mục của công ty."""
    if not name or name.startswith(("/", "\\")) or ".." in Path(name).parts:
        return None
    if not name.replace("\\", "/").startswith(f"{company.code}/"):
        return None
    root = company_root(company.code).resolve()
    path = (Path(settings.MEDIA_ROOT) / name).resolve()
    return path if root in path.parents else None


# --- Xuất -------------------------------------------------------------------
def export_company(company: Company, password: str) -> str:
    """Tạo file backup đã mã hoá, trả đường dẫn file tạm (người gọi tự xoá sau khi gửi xong)."""
    counts: dict[str, int] = {}
    with tempfile.TemporaryDirectory() as tmp:
        plain = Path(tmp) / "backup.zip"
        with zipfile.ZipFile(plain, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            for model in backup_models():
                qs = _queryset(model, company).order_by("pk")
                counts[model._meta.label] = qs.count()
                zf.writestr(f"data/{model._meta.label}.json", serializers.serialize("json", qs))
            missing = 0
            for f in CompanyFile.objects.filter(company=company).only("file"):
                path = _safe_file_path(company, f.file.name)
                if path and path.is_file():
                    zf.write(path, f"files/{f.file.name}")
                else:
                    missing += 1
            zf.writestr("manifest.json", json.dumps({
                "format": FORMAT_VERSION,
                "company": {"id": company.id, "code": company.code, "name": company.name},
                "created_at": timezone.now().isoformat(),
                "counts": counts,
                "files_missing_on_disk": missing,
            }, ensure_ascii=False, indent=2))
        fd, out = tempfile.mkstemp(prefix="autojob-backup-", suffix=".ajbak")
        with os.fdopen(fd, "wb") as dst, open(plain, "rb") as src:
            encrypt_file(src, dst, password)
    return out


# --- Khôi phục --------------------------------------------------------------
def _check_zip(zf: zipfile.ZipFile, company: Company) -> dict:
    infos = zf.infolist()
    if len(infos) > MAX_ENTRIES:
        raise BackupError("File backup có quá nhiều mục.")
    limit = company.max_storage_bytes
    total = sum(i.file_size for i in infos)
    if limit is not None and total > limit * 2 + 500 * 1024 * 1024:  # chống zip bomb
        raise BackupError("File backup lớn bất thường so với dung lượng gói của công ty.")
    try:
        manifest = json.loads(zf.read("manifest.json"))
    except (KeyError, ValueError) as exc:
        raise BackupError("File backup thiếu manifest.") from exc
    if manifest.get("format") != FORMAT_VERSION:
        raise BackupError("Phiên bản file backup không được hỗ trợ.")
    src = manifest.get("company") or {}
    if src.get("id") != company.id or src.get("code") != company.code:
        raise BackupError(f"Backup này của công ty khác ({src.get('code') or '?'}), không khôi phục vào công ty hiện tại.")
    return manifest


def _validate(obj, company: Company, user_ids: set[int]) -> None:
    """Chặn mọi bản ghi không thuộc công ty / có thể nâng quyền."""
    inst = obj.object
    label = inst._meta.label
    if label not in {m._meta.label for m in backup_models()}:
        raise BackupError(f"Backup chứa dữ liệu không hợp lệ ({label}).")
    if isinstance(inst, Profile):
        if inst.user_id not in user_ids:
            raise BackupError("Backup chứa hồ sơ của tài khoản ngoài công ty.")
        return
    if getattr(inst, "company_id", None) != company.id:
        raise BackupError("Backup chứa dữ liệu của công ty khác.")
    if isinstance(inst, User):
        # tài khoản khôi phục luôn là tài khoản công ty bình thường
        inst.is_superuser = False
        inst.is_staff = False
        obj.m2m_data = {k: v for k, v in (obj.m2m_data or {}).items() if k not in ("groups", "user_permissions")}


def restore_company(company: Company, upload, password: str, dry_run: bool = False) -> dict:
    """Khôi phục phần bị xoá từ file backup. dry_run=True → chỉ đếm, không ghi gì."""
    with tempfile.TemporaryDirectory() as tmp:
        plain = Path(tmp) / "backup.zip"
        with open(plain, "wb") as dst:
            decrypt_file(upload, dst, password)
        try:
            zf = zipfile.ZipFile(plain)
        except zipfile.BadZipFile as exc:
            raise BackupError("File backup hỏng.") from exc
        with zf:
            manifest = _check_zip(zf, company)
            pending = []
            names = set(zf.namelist())
            backup_user_ids: set[int] = set()
            for model in backup_models():
                name = f"data/{model._meta.label}.json"
                if name not in names:
                    continue
                for obj in serializers.deserialize("json", zf.read(name), ignorenonexistent=True):
                    if isinstance(obj.object, User):
                        backup_user_ids.add(obj.object.pk)
                    pending.append(obj)
            allowed_users = backup_user_ids | set(User.objects.filter(company=company).values_list("pk", flat=True))
            for obj in pending:
                _validate(obj, company, allowed_users)

            created: Counter = Counter()
            existing = 0
            with transaction.atomic(), muted():
                if connection.vendor == "postgresql":
                    cur = connection.cursor()
                    cur.execute("SET CONSTRAINTS ALL IMMEDIATE")  # lỗi khoá ngoại báo ngay ở từng bản ghi
                todo = []
                for obj in pending:
                    model = type(obj.object)
                    if model._default_manager.filter(pk=obj.object.pk).exists():
                        existing += 1
                    else:
                        todo.append(obj)
                # nhiều lượt: bản ghi phụ thuộc bản ghi khác chưa tạo sẽ được tạo ở lượt sau
                while todo:
                    failed = []
                    for obj in todo:
                        try:
                            with transaction.atomic():
                                obj.save()
                            created[obj.object._meta.label] += 1
                        except (IntegrityError, DatabaseError, DjangoValidationError, ValueError):
                            failed.append(obj)
                    if len(failed) == len(todo):
                        break
                    todo = failed
                skipped = [f"{o.object._meta.label}#{o.object.pk}" for o in todo]

                files_restored = 0
                for f in CompanyFile.objects.filter(company=company).only("file"):
                    member = f"files/{f.file.name}"
                    path = _safe_file_path(company, f.file.name)
                    if member not in names or path is None or path.exists():
                        continue
                    files_restored += 1
                    if not dry_run:
                        path.parent.mkdir(parents=True, exist_ok=True)
                        with zf.open(member) as src, open(path, "wb") as dst:
                            shutil.copyfileobj(src, dst)
                if dry_run:
                    transaction.set_rollback(True)
    return {
        "dry_run": dry_run,
        "backup_created_at": manifest.get("created_at"),
        "created": dict(created),
        "created_total": sum(created.values()),
        "existing": existing,
        "skipped": len(skipped),
        "skipped_samples": skipped[:20],
        "files_restored": files_restored,
    }
