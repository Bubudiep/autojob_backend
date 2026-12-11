"""Quy ước lưu file: FILES_ROOT/<company.code>/<category>/<YYYY>/<MM>/<uuid><ext>"""

import os
import secrets
import uuid
from pathlib import Path

from django.conf import settings
from django.utils import timezone

FILE_CATEGORIES = ("documents", "avatars", "imports", "exports", "branding")


def company_root(code: str) -> Path:
    return Path(settings.MEDIA_ROOT) / code


def ensure_company_dirs(code: str) -> Path:
    root = company_root(code)
    for category in FILE_CATEGORIES:
        (root / category).mkdir(parents=True, exist_ok=True)
    return root


def disk_usage(code: str) -> int:
    """Tổng dung lượng thực tế trên đĩa của thư mục công ty (byte)."""
    root = company_root(code)
    total = 0
    if root.exists():
        for dirpath, _, filenames in os.walk(root):
            for name in filenames:
                try:
                    total += (Path(dirpath) / name).stat().st_size
                except OSError:
                    pass
    return total


def generate_company_key() -> str:
    return "ck_" + secrets.token_urlsafe(24)


def _ext(filename: str) -> str:
    return Path(filename).suffix.lower()[:10]


def company_upload_to(instance, filename: str) -> str:
    """upload_to cho FileField của model có `company` và `category`.

    Tên file gốc không dùng trong đường dẫn (tránh ký tự lạ / trùng / lộ thông tin),
    chỉ giữ phần mở rộng. Tên gốc lưu ở field `original_name`.
    """
    now = timezone.localtime()
    category = getattr(instance, "category", "documents") or "documents"
    return f"{instance.company.code}/{category}/{now:%Y}/{now:%m}/{uuid.uuid4().hex}{_ext(filename)}"


def branding_upload_to(instance, filename: str) -> str:
    """Logo / ảnh đại diện / ảnh nền của công ty: <code>/branding/<uuid>.<ext>"""
    return f"{instance.code}/branding/{uuid.uuid4().hex}{_ext(filename)}"
